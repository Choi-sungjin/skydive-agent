"""No permission, camera, network or real weights required for these decoder tests."""
import hashlib
from importlib.util import find_spec
from pathlib import Path
import tempfile
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import numpy as np

from skydive import korean_vsr as vsr


def confident(ids):
    """Synthetic normalized output from one decoder head."""
    probs = np.full((len(ids), 72), 1e-9, dtype=float)
    probs[np.arange(len(ids)), ids] = 1 - 71e-9
    return np.log(probs)


class DecoderTests(TestCase):
    def test_legal_korean_transitions_and_completion(self):
        # ㅎ+ㅏ+ㄴ, ㄱ+ㅡ+ㄹ, space, ㄱ+ㅏ
        seq = [23, 24, 48, 5, 42, 52, 4, 5, 24]
        self.assertEqual(vsr._hangul(seq), "한글 가")
        for illegal in ([3], [23], [23, 4], [24, 24], [23, 24, 48, 65]):
            self.assertEqual(vsr._hangul(illegal), "")
        self.assertNotIn(vsr._END, vsr._allowed(vsr._SPACE))
        self.assertNotIn(vsr._END, vsr._allowed(23))
        self.assertNotIn(65, vsr._allowed(48))
        # Blank frames and repeated labels must not produce spurious syllables.
        ctc = confident([3, 23, 23, 24, 48, 3, 5, 42, 52, 4, 5, 24, 2, 3])

        def next_token(prefixes):
            return confident([(seq+[2])[min(len(p)-1, len(seq))] for p in prefixes])

        self.assertEqual(vsr._decode(ctc, next_token, Event()), ["한글 가"])

    def test_ctc_prefix_accounts_for_all_alignments(self):
        # Probabilities of the paths (a, a), (a, blank), (blank, a).
        blank = np.log([.2, .3])
        emissions = np.log([.8, .7])
        path = vsr._advance(np.r_[0., np.cumsum(blank)], emissions, blank)
        np.testing.assert_allclose(np.exp(path), [0., .8, .8*.7 + .8*.3 + .2*.7])

    def test_unusable_predictions_are_not_suggested(self):
        unknown = lambda rows: np.full((len(rows), 72), -np.log(72))  # noqa: E731
        self.assertEqual(vsr._decode(np.full((5, 72), -np.log(72)), unknown, Event()), [])
        for scores in (confident([3]*7), np.zeros((8, 1)),
                       np.full((10, 72), np.nan), np.zeros((vsr.MAX_FRAMES+1, 72))):
            unused = Mock()
            self.assertEqual(vsr._decode(scores, unused, Event()), [])
            unused.assert_not_called()
        for output in (np.zeros((1, 4)), np.full((1, 72), np.inf)):
            self.assertEqual(vsr._decode(confident([5, 24, 2]), lambda _: output, Event()), [])

    def test_collapsed_decoder_is_not_a_candidate(self):
        repeated = [16, 24] * 4 + [2]
        def next_token(rows):
            return confident([repeated[min(len(r)-1, len(repeated)-1)] for r in rows])
        self.assertEqual(vsr._decode(confident(repeated), next_token, Event()), [])

    def test_stop_during_search_and_before_loading(self):
        stop = Event()

        def interrupt(rows):
            stop.set()
            return confident([5]*len(rows))

        with self.assertRaisesRegex(ValueError, "cancelled"):
            vsr._decode(confident([5, 24, 2]), interrupt, stop)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            vsr.predict(None, 30, stop)

    def test_invalid_or_static_clip_cannot_open_checkpoint(self):
        rows = np.zeros((8, 224, 224, 3), dtype=np.uint8)
        with patch.object(vsr, "_read") as load:
            self.assertEqual(vsr.predict(rows, 30, Event()), [])
            for bad, fps in ((None, 30), (rows[:-1], 30), (rows[..., 0], 30),
                             (rows[:, :96], 30), (rows.astype(float), 30), (rows, True),
                             (rows, float("nan")), (rows, 0), (rows, 60),
                             (np.broadcast_to(rows[0], (100, 224, 224, 3)), 8),
                             (np.broadcast_to(rows[0], (vsr.MAX_FRAMES+1, 224, 224, 3)), 30)):
                with self.assertRaisesRegex(ValueError, "invalid_video"):
                    vsr.predict(bad, fps, Event())
            load.assert_not_called()

    def test_checkpoint_hash_size_and_symlink_checks(self):
        data = b"not a checkpoint"
        with tempfile.TemporaryDirectory() as root, patch.object(vsr, "MODEL_BYTES", len(data)), \
                patch.object(vsr, "MODEL_SHA256", hashlib.sha256(data).hexdigest()):
            path = Path(root) / "test.pt"
            path.write_bytes(data)
            link = Path(root) / "alias"
            link.symlink_to(path)
            with self.assertRaisesRegex(ValueError, "model_unavailable"):
                vsr._read(link, Event())
            with vsr._read(path, Event()) as original:
                for changed in (data[1:], data[::-1]):
                    path.write_bytes(changed)
                    with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                        vsr._read(path, Event())
                self.assertEqual(original.read(), data)

    @skipUnless(find_spec("torch"), "Optional local Korean model requires PyTorch")
    def test_spatial_grid_channel_order_and_temporal_resampling(self):
        import torch
        rows = np.zeros((9, 224, 224, 3), dtype=np.uint8)
        rows[..., 2] = 210
        rows[..., 0] = np.arange(9)[:, None, None]
        with torch.inference_mode():
            prepared = vsr._prepare(torch, rows, 25, Event())
        self.assertEqual(tuple(prepared.shape), (11, 3, 96, 96))
        self.assertEqual(prepared.device.type, "cpu")
        self.assertAlmostEqual(prepared.mean().item(), 0., places=5)
        self.assertAlmostEqual(prepared.std().item(), 1., places=5)
        self.assertGreater(prepared[0, 0, 0, 0], prepared[0, 2, 0, 0])
        self.assertGreater(prepared[-1, 2, 0, 0], prepared[0, 2, 0, 0])
        self.assertEqual(rows[0, 0, 0].tolist(), [0, 0, 210])

    @skipUnless(find_spec("torch"), "Optional local Korean model requires PyTorch")
    def test_beam_cache_matches_full_attention_when_rows_branch_and_reorder(self):
        import torch
        with torch.random.fork_rng(devices=[]), torch.inference_mode():
            torch.random.default_generator.manual_seed(43)
            reader = object.__new__(vsr._Reader)
            reader.torch = torch
            reader.fn = torch.nn.functional
            reader.params = {
                "embedder.weight": torch.randn(256, 72),
                "embedder.bias": torch.randn(256),
                "decoder.attdecoder.fc.weight": torch.randn(72, 256) / 16,
            }
            layer = torch.nn.TransformerDecoderLayer(256, 8, 128, dropout=0., batch_first=True)
            reader.decoder = torch.nn.TransformerDecoder(layer, num_layers=2).eval()
            memory = torch.randn(1, 17, 256)
            cached = vsr._BeamAttention(reader, memory)
            for rows in ([(1,)], [(1, 5), (1, 7), (1, 16)],
                         [(1, 16, 24), (1, 5, 44), (1, 16, 25)], [(1, 5, 44, 4)]):
                size = len(rows[0])
                mask = torch.ones((size, size), dtype=torch.bool).triu_(1)
                decoded = reader.decoder(cached.table[torch.tensor(rows)],
                                         memory.expand(len(rows), -1, -1), tgt_mask=mask)
                reference = reader._linear(decoded[:, -1], "decoder.attdecoder.fc").log_softmax(-1)
                np.testing.assert_allclose(cached(rows), reference.numpy(), rtol=1e-5, atol=1e-5)

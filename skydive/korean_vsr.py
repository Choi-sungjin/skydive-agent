"""Local, video-only Korean phrase suggestions from the OLKAVS visual checkpoint.

Independent inference implementation for the model format described at
https://github.com/IIP-Sogang/olkavs-avspeech (af2feda, MIT scripts).
The checkpoint, original training code and data are not bundled here.
Only the explicit, isolated inference worker should call predict().
"""
import hashlib
import io
import math
import os
import stat
import unicodedata

from .lip_model import MAX_FRAMES, MODEL_PATH, MODEL_BYTES, MODEL_SHA256

# Model's 72 tokens: PAD, SOS, EOS, CTC blank, space, 19 initial consonants,
# 21 vowels, 27 final consonants. The jamo order matches the Unicode standard.
_START, _END, _BLANK, _SPACE = 1, 2, 3, 4
_INITIAL, _VOWEL, _FINAL, _SIZE = 5, 24, 45, 72
_WIDTH = 5
_SPATIAL_SIZE = 96
_TARGET_FPS = 30


def _check(stopped):
    if stopped.is_set():
        raise ValueError("cancelled")


def _read(path, stopped):
    """Only deserialize the verified bytes. Never reopen a path after checking it."""
    _check(stopped)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != MODEL_BYTES:
                raise ValueError("model_not_confirmed")
            data = handle.read(MODEL_BYTES + 1)
    except OSError:
        raise ValueError("model_unavailable") from None
    _check(stopped)
    if len(data) != MODEL_BYTES or hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("model_not_confirmed")
    return io.BytesIO(data)


def _hangul(tokens):
    chars = []
    for token in tokens:
        if token == _SPACE:
            chars.append(" ")
        elif _INITIAL <= token < _VOWEL:
            chars.append(chr(0x1100 + token - _INITIAL))
        elif _VOWEL <= token < _FINAL:
            chars.append(chr(0x1161 + token - _VOWEL))
        elif _FINAL <= token < _SIZE:
            chars.append(chr(0x11A8 + token - _FINAL))
        else:
            return ""
    text = unicodedata.normalize("NFC", "".join(chars))
    return text if all("가" <= c <= "힣" or c == " " for c in text) else ""


def _allowed(last):
    """A complete Korean syllable must contain both an initial and a vowel."""
    if last in (_START, _SPACE):
        return range(_INITIAL, _VOWEL)
    if _INITIAL <= last < _VOWEL:
        return range(_VOWEL, _FINAL)
    if _VOWEL <= last < _SIZE:
        return (_END, _SPACE, *range(_INITIAL, _VOWEL),
                *(range(_FINAL, _SIZE) if last < _FINAL else ()))
    return ()


def _advance(prefix, emitted, blank):
    """Log P(exact prefix + character after t frames), including trailing blanks.

    Legal Hangul transitions never repeat the last token. Sum over all allowed
    onset times of the new token and then the onset of its trailing blank run.
    """
    import numpy as np
    outputs = np.empty_like(prefix)
    outputs[0] = -np.inf
    repeat = np.cumsum(emitted)
    nonblank = repeat + np.logaddexp.accumulate(prefix[:-1] + emitted - repeat)
    trail = np.cumsum(blank)
    ended = trail + np.logaddexp.accumulate(np.r_[-np.inf, nonblank[:-1]] + blank - trail)
    outputs[1:] = np.logaddexp(nonblank, ended)
    return outputs


def _decode(log_ctc, next_token, stopped, *, width=_WIDTH):
    """Joint CTC-prefix/attention beam. Neither branch sees prompt text."""
    import numpy as np
    _check(stopped)
    if (log_ctc.ndim != 2 or log_ctc.shape[1] != _SIZE or not 3 <= len(log_ctc) <= MAX_FRAMES
            or not np.isfinite(log_ctc).all()):
        return []
    blank = log_ctc[:, _BLANK]
    if np.exp(blank).mean() > .985:
        return []
    active = [((_START,), np.r_[0., np.cumsum(blank)], 0.)]
    finished = []
    # Every emitted character consumes at least one camera frame.
    for _ in range(min(len(log_ctc), 160)):
        _check(stopped)
        attention = next_token([seq for seq, _, _ in active])
        if attention.shape != (len(active), _SIZE) or not np.isfinite(attention).all():
            return []
        candidates = []
        for row, (seq, path, prior) in enumerate(active):
            # Onset is disjoint across time for a given new token.
            prefix_scores = np.logaddexp.reduce(path[:-1, None] + log_ctc, axis=0)
            # A completed sentence must account for the *whole* clip. Scoring
            # EOS as a prefix would favor a single syllable at the very start.
            prefix_scores[_END] = _advance(path, log_ctc[:, _END], blank)[-1]
            att = prior + attention[row]
            scores = .6 * prefix_scores + .4 * att
            for c in _allowed(seq[-1]):
                score = float(scores[c])
                if not math.isfinite(score):
                    continue
                if c == _END:
                    finished.append((score, seq[1:]))
                else:
                    candidates.append((score, row, c, float(att[c])))
        candidates.sort(reverse=True)
        finished.sort(reverse=True)
        finished = finished[:width]
        needed = min(3, width)
        if not candidates or (len(finished) >= needed and candidates[0][0] <= finished[needed-1][0]):
            break
        active = [(active[i][0] + (c,), _advance(active[i][1], log_ctc[:, c], blank), att)
                  for _, i, c, att in candidates[:width]]
    _check(stopped)
    if not finished:
        return []
    # Keep only plausible alternatives within a small log-score range. An
    # uncertain take should offer no Korean candidate instead of filling the
    # prompt with a collapsed decoder output. These scores are not probabilities.
    best = finished[0][0]
    result = []
    for score, ids in finished:
        if score < best - 6 or score < -2.5 * (len(ids) + 1):
            continue
        text = _hangul(ids)
        compact = text.replace(" ", "")
        if not compact or (len(compact) >= 3 and len(set(compact)) == 1):
            continue
        if text not in result:
            result.append(text)
    return result[:3]


class _BeamAttention:
    """Decode only the new token. Keep the beam cache local to one video prefix."""

    def __init__(self, reader, memory):
        self.reader = reader
        self.table = reader.params["embedder.weight"].t() + reader.params["embedder.bias"]
        self.parents = {}
        self.cache = []
        self.cross = []
        for layer in reader.decoder.layers:
            a = layer.multihead_attn
            # The video memory is shared by all hypotheses at every decoding step.
            kv = reader.fn.linear(memory, a.in_proj_weight[256:], a.in_proj_bias[256:])
            self.cross.append(kv.view(-1, 2, 8, 32).permute(1, 2, 0, 3).contiguous().unbind(0))

    def __call__(self, ids):
        torch, fn = self.reader.torch, self.reader.fn
        batch = len(ids)
        x = self.table[torch.tensor([seq[-1] for seq in ids], device="cpu")]
        if self.parents:
            # Beam pruning can reorder, duplicate or discard any previous row.
            rows = torch.tensor([self.parents[seq[:-1]] for seq in ids], device="cpu")
        updated = []
        for index, layer in enumerate(self.reader.decoder.layers):
            a = layer.self_attn
            qkv = fn.linear(x, a.in_proj_weight, a.in_proj_bias).view(batch, 3, 8, 1, 32)
            kv = qkv[:, 1:]
            if self.parents:
                kv = torch.cat((self.cache[index].index_select(0, rows), kv), dim=3)
            updated.append(kv)
            # Every cached token is in the current token's causal past.
            y = fn.scaled_dot_product_attention(qkv[:, 0], kv[:, 0], kv[:, 1])
            x = layer.norm1(x + a.out_proj(y.reshape(batch, 256)))

            a = layer.multihead_attn
            q = fn.linear(x, a.in_proj_weight[:256], a.in_proj_bias[:256]).view(batch, 8, 1, 32)
            k, v = self.cross[index]
            y = fn.scaled_dot_product_attention(q, k.expand(batch, -1, -1, -1), v.expand(batch, -1, -1, -1))
            x = layer.norm2(x + a.out_proj(y.reshape(batch, 256)))
            x = layer.norm3(x + layer.linear2(fn.relu(layer.linear1(x))))
        self.parents = {seq: row for row, seq in enumerate(ids)}
        self.cache = updated
        return self.reader._linear(x, "decoder.attdecoder.fc").log_softmax(-1).numpy()


class _Reader:
    """Single-clip inference. Only the spatial front end needs large work buffers."""

    def __init__(self, torch, params, stopped):
        self.torch = torch
        self.fn = torch.nn.functional
        self.params = params
        self.stopped = stopped
        # A meta module lets us reuse the exact tensors from the checkpoint.
        with torch.device("meta"):
            layer = torch.nn.TransformerDecoderLayer(
                d_model=256, nhead=8, dim_feedforward=2048, dropout=0., batch_first=True)
            self.decoder = torch.nn.TransformerDecoder(layer, num_layers=6)
        prefix = "decoder.attdecoder.decoder."
        self.decoder.load_state_dict(
            {k[len(prefix):]: v for k, v in params.items() if k.startswith(prefix)},
            strict=True, assign=True)
        self.decoder.eval()
        self.preview_cache = None

    def preview_front(self, images, rgb):
        # Only tentative results reuse spatial features. Each update revisits
        # the temporal convolution's last two outputs with new right context.
        # A replacement or a change of sentence invalidates the prefix.
        stamps = tuple(hashlib.sha256(row).digest() for row in rgb)
        cut = 0
        if self.preview_cache is not None:
            old, prior = self.preview_cache
            if len(old) < len(stamps) and stamps[:len(old)] == old:
                cut = len(old) - 2
        if cut >= 2:
            tail = self.front(images[cut-2:])[2:]
            embedding = self.torch.cat((prior[:cut], tail))
        else:
            embedding = self.front(images)
        self.preview_cache = (stamps, embedding)
        return embedding

    def _pair(self, key):
        return self.params[key+".weight"], self.params.get(key+".bias")

    def _batchnorm(self, x, key):
        return self.fn.batch_norm(x, self.params[key+".running_mean"], self.params[key+".running_var"],
                                  *self._pair(key))

    def _linear(self, x, key):
        return self.fn.linear(x, *self._pair(key))

    def _norm(self, x, key):
        return self.fn.layer_norm(x, (256,), *self._pair(key))

    def front(self, normalized):
        """Compute a residual spatial embedding for every frame, with two frames of context."""
        torch, f = self.torch, self.fn
        n = len(normalized)
        images = f.pad(normalized.transpose(0, 1).unsqueeze(0), (0, 0, 0, 0, 2, 2))
        segments = []
        stem = "encoder.front.conv1."
        for i in range(0, n, 16):
            _check(self.stopped)
            chunk = images[:, :, i:i+20]
            x = f.conv3d(chunk, *self._pair(stem+"0"), stride=(1, 2, 2))
            x = self._batchnorm(x, stem+"1").relu_()[0].transpose(0, 1)
            x = f.max_pool2d(x, 3, stride=2).contiguous(memory_format=torch.channels_last)
            for stage in range(2, 6):
                for unit in range(2):
                    path = f"encoder.front.conv{stage}.{unit}."
                    stride = 2 if stage > 2 and unit == 0 else 1
                    shortcut = f.conv2d(x, *self._pair(path+"shortcut"), stride=2) if stride == 2 else x
                    for k in (0, 3):
                        y = f.conv2d(x, *self._pair(path+f"conv.{k}"), stride=stride if k == 0 else 1, padding=1)
                        x = self._batchnorm(y, path+f"conv.{k+1}").relu_()
                    x = x + shortcut
            segments.append(x.mean((-1, -2)).cpu())
        return torch.cat(segments)

    def _attention(self, x, key):
        f = self.fn
        n = x.shape[1]
        normalized = self._norm(x, key+".layer_norm")
        pos = self.params[key+".positional_encoding.pe"][:, :n]
        a = key+".attention."

        def heads(name, data=normalized):
            return self._linear(data, a+name+"_proj.linear").view(1, n, 8, 32).transpose(1, 2)

        query = heads("query")
        content = (query + self.params[a+"u_bias"][:, None]) @ heads("key").transpose(-1, -2)
        logits = (query + self.params[a+"v_bias"][:, None]) @ heads("pos", pos).transpose(-1, -2)
        # The checkpoint uses Transformer-XL's relative shift and divides
        # by sqrt(model width), not sqrt(head width).
        shifted = f.pad(logits, (1, 0)).flatten(2)[:, :, n:].view_as(logits)
        weights = ((content + shifted) / 16).softmax(-1)
        context = (weights @ heads("value")).transpose(1, 2).reshape(1, n, 256)
        return self._linear(context, a+"out_proj.linear")

    def _feed(self, x, key):
        x = self._norm(x, key+".0")
        x = self.fn.silu(self._linear(x, key+".1.linear"))
        return self._linear(x, key+".4.linear")

    def temporal(self, embedding):
        f = self.fn
        x = self._linear(embedding.unsqueeze(0), "encoder.projection")
        for layer in range(12):
            _check(self.stopped)
            p = f"encoder.back.layers.{layer}.sequential."
            x = x + .5*self._feed(x, p+"0.module.sequential")
            x = x + self._attention(x, p+"1.module")
            c = p+"2.module.sequential."
            y = self._norm(x, c+"0").transpose(1, 2)
            y = f.glu(f.conv1d(y, *self._pair(c+"2.conv")), dim=1)
            y = f.conv1d(y, *self._pair(c+"4.conv"), groups=256, padding=15)
            y = f.silu(self._batchnorm(y, c+"5"))
            x = x + f.conv1d(y, *self._pair(c+"7.conv")).transpose(1, 2)
            x = self._norm(x + .5*self._feed(x, p+"3.module.sequential"), p+"4")
        x = self._linear(x, "medium.linear_1").transpose(1, 2)
        x = self._batchnorm(x, "medium.batchnorm").relu_().transpose(1, 2)
        return self._linear(x, "medium.linear_2")

    def read(self, embedding, *, preview=False):
        memory = self.temporal(embedding)
        ctc = self._linear(memory[0], "decoder.ctcdecoder.fc").log_softmax(-1)
        attend = _BeamAttention(self, memory)
        return _decode(ctc.double().numpy(), attend, self.stopped, width=2 if preview else _WIDTH)


def _prepare(torch, rgb, fps, stopped):
    """Map the camera's 224-pixel RGB crops to the trained 96-pixel BGR grid."""
    import numpy as np

    count = round(len(rgb) * _TARGET_FPS / fps)
    if not 8 <= count <= MAX_FRAMES:
        raise ValueError("invalid_video")
    indices = np.rint(np.linspace(0, len(rgb)-1, count)).astype(int)
    # Resize before normalization, in small batches. Avoid materializing
    # a second float32 copy of the entire 224x224 clip under memory pressure.
    images = torch.empty((count, 3, _SPATIAL_SIZE, _SPATIAL_SIZE), device="cpu", dtype=torch.float32)
    for i in range(0, count, 16):
        _check(stopped)
        batch = np.ascontiguousarray(rgb[indices[i:i+16], ..., ::-1])
        source = torch.from_numpy(batch).permute(0, 3, 1, 2).float()
        resized = torch.nn.functional.interpolate(
            source, size=(_SPATIAL_SIZE, _SPATIAL_SIZE), mode="bilinear", align_corners=False)
        images[i:i+16] = resized.round_()
    std, mean = torch.std_mean(images)
    if std.item() < 1:
        raise ValueError("invalid_video")
    return images.sub_(mean).div_(std)


def load_reader(stopped, path=None):
    """Verify and load the weights once per explicitly started camera session."""
    _check(stopped)
    try:
        import torch
    except ImportError:
        raise ValueError("torch_unavailable") from None
    # The parent runs this in a dedicated short-lived process.
    torch.set_num_threads(min(torch.get_num_threads(), 3))
    with torch.inference_mode():
        with _read(path or MODEL_PATH, stopped) as verified:
            try:
                state = torch.load(verified, map_location="cpu", weights_only=True)
            except Exception:
                raise ValueError("model_not_confirmed") from None
        _check(stopped)
        return _Reader(torch, state, stopped)


def predict(rgb, fps, stopped, *, path=None, reader=None, preview=False):
    """Return up to three draft candidates for one short, time-ordered mouth video."""
    _check(stopped)
    import numpy as np
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8 or rgb.ndim != 4
            or rgb.shape[1:] != (224, 224, 3) or not 8 <= len(rgb) <= MAX_FRAMES
            or type(fps) not in (int, float) or not 8 <= fps <= 61
            or not 8 <= round(len(rgb) * _TARGET_FPS / fps) <= MAX_FRAMES):
        raise ValueError("invalid_video")
    if reader is not None and not preview:
        reader.preview_cache = None
    if np.max(np.abs(np.diff(rgb[:, ::12, ::12, :].astype(np.int16), axis=0))) <= 2:
        return []
    if reader is None:
        reader = load_reader(stopped, path)
    with reader.torch.inference_mode():
        images = _prepare(reader.torch, rgb, fps, stopped)
        # A final draft always sees a fresh pass with whole-utterance
        # normalization and a wider beam, regardless of preview scheduling.
        features = reader.preview_front(images, rgb) if preview and fps == _TARGET_FPS else reader.front(images)
        return reader.read(features, preview=preview)

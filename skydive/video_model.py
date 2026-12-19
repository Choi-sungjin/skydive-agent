"""Offline inference on one time-ordered RGB clip. No capture, media files or network."""
import math
from threading import Lock


MODEL_ID = "HuggingFaceTB/SmolVLM2-500M-Video-Instruct"
EDGE = 384


class VideoModel:
    """Reuse one local model across clips. Captions are observations, not commands."""

    def __init__(self):
        # Keep the optional video stack out of the CLI and the review window's startup.
        import torch
        from transformers import SmolVLMForConditionalGeneration, SmolVLMProcessor

        # Match the checkpoint's text dtype where the accelerator supports it.
        if torch.backends.mps.is_available():
            self.device = "mps"
            self.dtype = torch.bfloat16 if torch.backends.mps.is_macos_or_newer(14, 0) else torch.float32
        elif torch.cuda.is_available():
            self.device = "cuda"
            self.dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float32
        else:
            self.device, self.dtype = "cpu", torch.float32
        local = dict(local_files_only=True, trust_remote_code=False)
        self.processor = SmolVLMProcessor.from_pretrained(MODEL_ID, **local)
        self.model = SmolVLMForConditionalGeneration.from_pretrained(
            MODEL_ID, dtype=self.dtype, attn_implementation="sdpa", use_safetensors=True, **local
        ).eval().to(self.device)
        # Match the stream's longest edge instead of upscaling to 512. One
        # visual token represents a square of patch_size * scale_factor pixels.
        config = self.model.config
        self.processor.video_processor.max_image_size = {"longest_edge": EDGE}
        self.processor.image_seq_len = (EDGE // config.vision_config.patch_size // config.scale_factor) ** 2
        self._lock = Lock()

    def describe(self, frames, fps: float, question: str) -> str:
        """Describe one in-memory uint8 [time, 256, 384, RGB] clip at its actual FPS."""
        import numpy as np
        import torch
        from PIL.Image import Resampling

        if (not isinstance(frames, np.ndarray) or frames.dtype != np.uint8
                or frames.ndim != 4 or frames.shape[1:] != (256, 384, 3)
                or not 2 <= len(frames) <= 64):
            raise ValueError("Expected an RGB uint8 clip shaped [2..64, 256, 384, 3]")
        if type(fps) not in (int, float) or not 0.01 <= fps <= 240 or not math.isfinite(fps):
            raise ValueError("Invalid clip frame rate")
        if (type(question) is not str or not question.strip() or len(question) > 1000
                or any(t in question for t in ("<video>", "<image>", "<|", "<end_of_utterance>"))):
            raise ValueError("Expected one plain-text question")

        count, height, width, _ = frames.shape
        metadata = dict(total_num_frames=count, height=height, width=width, fps=float(fps),
                        duration=count / fps, frames_indices=list(range(count)))
        messages = [{"role": "user", "content": [{"type": "video"}, {"type": "text", "text": question}]}]
        with self._lock, torch.inference_mode():
            prompt = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            # One batch, one video. Disable the processor's optional frame subsampling.
            inputs = self.processor(
                text=prompt, videos=[[np.ascontiguousarray(frames)]], return_tensors="pt",
                videos_kwargs=dict(video_metadata=metadata, do_sample_frames=False,
                                   size={"longest_edge": EDGE}, resample=Resampling.BICUBIC),
            )
            if tuple(inputs["pixel_values"].shape[:2]) != (1, count):
                raise RuntimeError("Video processing changed the temporal dimension")
            inputs = inputs.to(device=self.device, dtype=self.dtype)
            output = self.model.generate(**inputs, min_new_tokens=1, max_new_tokens=64,
                                         do_sample=False, use_cache=True)
            generated = output[:, inputs["input_ids"].shape[1]:].cpu()
            result = self.processor.batch_decode(generated, skip_special_tokens=True)[0].strip()
            if not result:
                raise RuntimeError("video_empty_description")
            return result

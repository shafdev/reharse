# backend/app/providers/vad/detector.py
#
# Silero VAD — pre-trained LSTM model for accurate speech/noise separation.
# Much more robust than webrtcvad against music, notifications, and fan noise.
#
# Model requirements (hard constraints from Silero):
#   - Sample rate : 16 000 Hz
#   - Chunk size  : exactly 512 samples = 1024 bytes = 32 ms per frame

import logging
from typing import Optional

import numpy as np
import torch

from ...config import get_settings

logger = logging.getLogger(__name__)


class VADState:
    SILENCE = "silence"
    SPEECH  = "speech"


class VoiceActivityDetector:

    # ── Audio format ──────────────────────────────────────────────────────────
    # Silero requires EXACTLY 512 samples per call at 16 kHz.
    # 512 samples × 2 bytes/sample (16-bit) = 1024 bytes = 32 ms of audio.
    # The browser streams arbitrary-sized chunks, so we buffer and slice below.
    FRAME_DURATION_S  = 0.032   # 32 ms per frame
    FRAME_SIZE_BYTES  = 1024    # 512 samples × 2 bytes
    SAMPLE_RATE       = 16000   # Hz — must match what the browser sends

    # ── Detection thresholds ──────────────────────────────────────────────────
    # Silero returns a probability 0.0–1.0 for each frame.
    # 0.0 = definitely silence, 1.0 = definitely speech.
    SPEECH_THRESHOLD = 0.5  # frames above this count as "voiced"
                            # lower → more sensitive (catches soft speech, more false positives)
                            # higher → stricter  (misses soft speech, fewer false positives)

    # Require N consecutive voiced frames before firing "speech_started".
    # Prevents a single loud noise (cough, click) from triggering a false start.
    # 5 frames × 32 ms = ~160 ms of continuous speech needed.
    SPEECH_FRAMES_REQUIRED = 5

    # After "speech_ended" fires, keep collecting this many extra frames.
    # Captures the natural tail of the last word (breath, plosive release)
    # so the STT model doesn't get audio that's cut off mid-syllable.
    # 5 frames × 32 ms = ~160 ms of tail audio.
    HANGOVER_FRAMES = 5

    def __init__(self):
        self.settings = get_settings()

        # Download (first run only) and load the Silero VAD model.
        # The model is a small LSTM (~2 MB) cached at ~/.cache/torch/hub/.
        # It maintains internal hidden state across frames so it has
        # "memory" of recent audio — much smarter than per-frame classifiers.
        logger.info("Loading Silero VAD model (first run downloads ~2 MB)...")
        self._model, _ = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            force_reload=False,  # use cached model after first download
            verbose=False,       # suppress torch hub download progress logs
            trust_repo=True,     # skip interactive "do you trust this?" prompt
        )
        self._model.eval()  # switch to inference mode (disables dropout etc.)
        logger.info("Silero VAD ready.")

        # ── State machine ──────────────────────────────────────────────────────
        # Two states: SILENCE (waiting for speech) and SPEECH (user is talking).
        self.state = VADState.SILENCE

        # Raw bytes accumulate here because the browser sends arbitrary chunk
        # sizes. We slice off exactly FRAME_SIZE_BYTES at a time for Silero.
        self._buffer = bytearray()

        # How many consecutive voiced frames we've seen while in SILENCE state.
        # Resets to 0 on any silent frame so a single noise can't accumulate.
        self._speech_frames = 0

        # How many consecutive silent frames we've seen while in SPEECH state.
        # When this reaches _silence_threshold, we fire "speech_ended".
        self._silence_frames = 0

        # Countdown of tail frames to collect after "speech_ended" fires.
        # Auto-decrements each frame in process_audio — caller just reads it.
        self._hangover_remaining = 0

        self._total_frames_processed = 0

        # Convert silence_timeout_seconds (e.g. 1.5s) into a frame count.
        # e.g. 1.5s / 0.032s = ~47 silent frames before speech_ended fires.
        self._silence_threshold = int(
            self.settings.silence_timeout_seconds / self.FRAME_DURATION_S
        )

    def _is_voiced(self, frame: bytes) -> bool:
        # Convert raw 16-bit PCM bytes → numpy float32 array.
        # int16 range is -32768 to +32767, dividing by 32768 normalises to [-1, 1]
        # which is what Silero's model expects as input.
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0

        # Wrap in a PyTorch tensor — shape is (512,), a 1-D vector of samples.
        tensor = torch.from_numpy(samples)

        # Run the LSTM model. torch.no_grad() skips gradient tracking since
        # we're doing inference, not training — saves memory and is faster.
        with torch.no_grad():
            prob = self._model(tensor, self.SAMPLE_RATE).item()  # float 0.0–1.0
        # print("prob:", prob)
        return prob >= self.SPEECH_THRESHOLD

    def process_audio(self, audio_chunk: bytes) -> Optional[str]:
        """
        Feed raw PCM audio (any size) into the detector.

        Returns:
            "speech_started"  — SPEECH_FRAMES_REQUIRED consecutive voiced frames
            "speech_ended"    — silence timeout reached
            None              — no state change this chunk
        """
        # Append the new bytes onto whatever was left over from the previous call.
        self._buffer.extend(audio_chunk)
        # print("buffer length:", len(self._buffer))
        # Keep slicing off 32 ms frames until the buffer runs out.
        # Any leftover bytes (< 1024) stay in _buffer for the next call.
        while len(self._buffer) >= self.FRAME_SIZE_BYTES:
            # print(f"buffer length {len(self._buffer)}")
            # print(f"Processing frame {self._total_frames_processed}")
            frame = bytes(self._buffer[:self.FRAME_SIZE_BYTES])
            del self._buffer[:self.FRAME_SIZE_BYTES]  # consume those bytes
            self._total_frames_processed += 1

            # Tick down the post-speech tail window each frame automatically.
            # This means hangover_remaining reaches 0 after HANGOVER_FRAMES
            # frames of new audio arrive, without any caller intervention.
            # print("hangover_remaining:", self._hangover_remaining)
            if self._hangover_remaining > 0:
                self._hangover_remaining -= 1

            # Ask Silero: is this frame speech or not?
            voiced = self._is_voiced(frame)

            # ── SILENCE state: looking for the start of speech ─────────────────
            if self.state == VADState.SILENCE:
                if voiced:
                    # Count up consecutive voiced frames.
                    self._speech_frames += 1
                    if self._speech_frames >= self.SPEECH_FRAMES_REQUIRED:
                        # Enough consecutive voiced frames — user started speaking.
                        self.state = VADState.SPEECH
                        self._speech_frames  = 0  # reset for next time
                        self._silence_frames = 0
                        logger.debug("VAD → SPEECH")
                        return "speech_started"
                else:
                    # A silent frame resets the run — we need N *consecutive* voiced frames.
                    self._speech_frames = 0

            # ── SPEECH state: looking for the end of speech ────────────────────
            else:
                if voiced:
                    # Still talking — reset the silence run counter.
                    self._silence_frames = 0
                else:
                    # Silent frame — count up toward the timeout.
                    self._silence_frames += 1
                    if self._silence_frames >= self._silence_threshold:
                        # User has been silent long enough — speech is over.
                        self.state = VADState.SILENCE
                        self._silence_frames     = 0
                        self._speech_frames      = 0
                        # Start the hangover window so the caller can capture the tail.
                        self._hangover_remaining = self.HANGOVER_FRAMES
                        logger.debug(
                            "VAD → SILENCE (after %.1fs of silence)",
                            self._silence_threshold * self.FRAME_DURATION_S,
                        )
                        return "speech_ended"

            # Periodic heartbeat log — fires every ~2 seconds (64 × 32 ms).
            if self._total_frames_processed % 64 == 0:
                logger.debug(
                    "VAD tick: state=%s speech_frames=%d silence_frames=%d/%d",
                    self.state, self._speech_frames,
                    self._silence_frames, self._silence_threshold,
                )

        # No state change occurred while processing this chunk.
        return None

    @property
    def hangover_remaining(self) -> int:
        """
        Frames remaining in the post-speech tail window.
        Decrements automatically as audio arrives via process_audio.
        Check this after "speech_ended" to know when to stop buffering
        audio for the STT transcription call.
        """
        return self._hangover_remaining

    def reset(self):
        self.state               = VADState.SILENCE
        self._buffer.clear()
        self._speech_frames      = 0
        self._silence_frames     = 0
        self._hangover_remaining = 0
        self._total_frames_processed = 0
        # Clear the LSTM's internal hidden state so audio from the previous
        # session doesn't influence detection in the next one.
        self._model.reset_states()
        logger.debug("VAD reset")

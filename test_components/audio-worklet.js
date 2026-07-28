// frontend/public/audio-worklet.js

class PCMProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // 2048 frames at 16kHz is 128ms of audio.
    // This allows frequent enough updates to the WebSocket.
    this.bufferSize = 2048;
    this.buffer = new Int16Array(this.bufferSize);
    this.offset = 0;
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];

    // If no input or channel data is present, do nothing but keep processor alive
    if (!input || !input[0]) return true;

    const channelData = input[0];

    // The AudioContext will be configured to 16000Hz.
    // AudioWorklet provides Float32 values between -1.0 and 1.0.
    // We must convert this to 16-bit PCM for the Python/FastAPI backend.

    for (let i = 0; i < channelData.length; i++) {
      // 1. Clamp the float32 value between -1 and 1
      const s = Math.max(-1, Math.min(1, channelData[i]));

      // 2. Convert to 16-bit integer
      const int16 = s < 0 ? s * 0x8000 : s * 0x7FFF;

      this.buffer[this.offset++] = int16;

      // 3. When buffer is full, post it to the main thread
      if (this.offset >= this.bufferSize) {
        // We create a copy to avoid SharedArrayBuffer issues and mutation
        const copy = new Int16Array(this.buffer);

        // Transfer the buffer for performance (zero-copy if possible)
        this.port.postMessage(copy.buffer, [copy.buffer]);

        // Reset offset for the next batch
        this.offset = 0;
      }
    }

    // Returning true keeps the processor alive
    return true;
  }
}

registerProcessor('pcm-processor', PCMProcessor);

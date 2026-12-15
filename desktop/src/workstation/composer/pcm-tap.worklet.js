// Hands the microphone's samples to the page in batches of about 40 ms (voice.ts resamples and sends them).
class PcmTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.batch = new Float32Array(2048);
    this.size = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      for (let i = 0; i < channel.length; i += 1) {
        this.batch[this.size++] = channel[i];
        if (this.size === this.batch.length) {
          this.port.postMessage(this.batch.slice());
          this.size = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor('pcm-tap', PcmTap);

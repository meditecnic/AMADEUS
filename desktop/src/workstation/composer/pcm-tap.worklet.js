const SAMPLES_PER_BATCH = 2048;

class PcmTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.batch = new Float32Array(SAMPLES_PER_BATCH);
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

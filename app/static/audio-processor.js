class MonoAudioProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.stopping = false;
    this.port.onmessage = (event) => {
      if (event.data?.type === "stop") {
        this.stopping = true;
        this.port.postMessage({ type: "stopped" });
      }
    };
  }

  process(inputs, outputs) {
    for (const channel of outputs[0] ?? []) {
      channel.fill(0);
    }

    if (this.stopping) return true;

    const inputChannels = inputs[0];
    if (!inputChannels || inputChannels.length === 0) return true;

    const frameCount = inputChannels[0].length;
    const mono = new Float32Array(frameCount);
    const channelScale = 1 / inputChannels.length;
    for (const channel of inputChannels) {
      for (let index = 0; index < frameCount; index += 1) {
        mono[index] += channel[index] * channelScale;
      }
    }
    this.port.postMessage(mono, [mono.buffer]);
    return true;
  }
}

registerProcessor("mono-audio-processor", MonoAudioProcessor);

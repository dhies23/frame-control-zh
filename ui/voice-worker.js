// Voice input's speech-to-text, in its own thread so the page stays responsive (ui/voice-input.js).
// Whisper runs here with transformers.js and ONNX Runtime Web from ui/vendor/transformers-4.3.2.
// The model comes only from this app's server (/voice-model/, verified by ui/frame_voice.py),
// never from the internet, and the audio never leaves this computer.
import { pipeline, env } from "/vendor/transformers/transformers.min.js";

env.allowRemoteModels = false;
env.allowLocalModels = true;
env.localModelPath = "/voice-model/";
env.useBrowserCache = false;
env.backends.onnx.wasm.wasmPaths = {
  mjs: "/vendor/transformers/ort-wasm-simd-threaded.mjs",
  wasm: "/vendor/transformers/ort-wasm-simd-threaded.wasm",
};
env.backends.onnx.wasm.numThreads = 1;

let asr = null;
self.onmessage = async ({ data }) => {
  try {
    asr ||= await pipeline("automatic-speech-recognition", "onnx-community/whisper-tiny", { dtype: "q8", device: "wasm" });
    // No language hint: the system's language says nothing about what's spoken (an English
    // speaker on a German system got German nonsense), and Whisper then writes English.
    const out = await asr(data.audio, { task: "transcribe", chunk_length_s: 30, stride_length_s: 5 });
    self.postMessage({ id: data.id, text: String((out && out.text) || "").trim() });
  } catch (e) {
    self.postMessage({ id: data.id, error: String((e && e.message) || e) });
  }
};

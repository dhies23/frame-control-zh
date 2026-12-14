# transformers.js 4.3.2 and ONNX Runtime Web for voice input

Used only by voice input (ui/voice-input.js, ui/voice-worker.js), which turns speech into
text on this computer. The speech model itself isn't here: ui/frame_voice.py downloads it
on first use, pinned and checked by SHA-256.

- `transformers.min.js`: `@huggingface/transformers@4.3.2` `dist/transformers.min.js`
  (Apache-2.0, TRANSFORMERS-LICENSE.txt). It bundles ONNX Runtime Web's JavaScript.
- `ort-wasm-simd-threaded.mjs` and `.wasm`: `onnxruntime-web@1.31.0-dev.20260914-8d85527a0`
  `dist/`, the exact version transformers.js 4.3.2 depends on (MIT, ONNXRUNTIME-LICENSE.txt).
  The default asyncify build is twice the size; the page points ONNX Runtime at this one.

To update, `npm i @huggingface/transformers@<version>` in a scratch directory, copy the same
three files and both licenses, and update the SHA-256 list in tests/test_voice.py.

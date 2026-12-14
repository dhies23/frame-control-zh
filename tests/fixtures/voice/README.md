# Voice input test recording

`ask-not.wav`: the first 5.5 seconds of John F. Kennedy's 1961 inaugural address
("And so, my fellow Americans, ask not…"), a public-domain US government recording,
as `tests/jfk.flac` in OpenAI's Whisper repository (MIT). 16 kHz mono 16-bit.
`app/test/voice-input-e2e.test.js` plays it through Chromium's fake microphone.

// Puts a PNG or JPEG (a screenshot) on this computer's clipboard as an image.
// Electron 44 removed clipboard.writeImage: images now go through the async
// clipboard.write with a ClipboardItem. Only PNG bytes are written, so a JPEG
// is decoded and re-encoded first. Rejects if the bytes aren't an image or the
// write fails, so the page can say the copy failed.
async function writeImageToClipboard({ clipboard, ClipboardItem, nativeImage }, bytes) {
  const img = nativeImage.createFromBuffer(Buffer.from(bytes));
  if (img.isEmpty()) throw new Error("不是图片");
  await clipboard.write([new ClipboardItem({ "image/png": new Blob([img.toPNG()], { type: "image/png" }) })]);
}

module.exports = { writeImageToClipboard };

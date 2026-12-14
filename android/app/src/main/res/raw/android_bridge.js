(() => {
  if (typeof FrameNative === 'undefined' || window.frameApp) return;

  const waiting = new Map();
  let seq = 0;
  const CHUNK_BYTES = 192 * 1024;
  const MAX_IMAGE_BYTES = 64 * 1024 * 1024;
  const MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024;
  const ANDROID_RECONNECT_MSG =
    'Lost the connection to the Frame. Wake the headset, check Wi-Fi or Tailscale, or tap Change headset to reconnect.';

  window.__frameReply = (id, ok, json) => {
    const pending = waiting.get(id);
    if (!pending) return;
    waiting.delete(id);
    if (ok) pending.resolve(JSON.parse(json));
    else pending.reject(new Error(JSON.parse(json)));
  };

  const call = (name, arg) =>
    new Promise((resolve, reject) => {
      const id = ++seq;
      waiting.set(id, { resolve, reject });
      FrameNative.postMessage(JSON.stringify({ id, name, arg: arg ?? null }));
    });

  const blobToBase64 = (blob) =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        const comma = result.indexOf(',');
        resolve(comma >= 0 ? result.slice(comma + 1) : '');
      };
      reader.onerror = () => reject(new Error("Couldn't read the file"));
      reader.readAsDataURL(blob);
    });

  async function streamBlob(blob, name, image, mimeOverride) {
    const max = image ? MAX_IMAGE_BYTES : MAX_FILE_BYTES;
    if (!blob || typeof blob.size !== 'number') {
      throw new Error('Nothing to save');
    }
    if (image && blob.size === 0) {
      throw new Error('Image is empty');
    }
    if (blob.size > max) {
      throw new Error(image ? 'Image exceeds 64 MiB limit' : 'File exceeds 2 GiB limit');
    }
    const head = image ? await blobToBase64(blob.slice(0, 32)) : '';
    const started = await call('startSave', {
      name: name || (image ? 'Frame-image.png' : 'Frame-download'),
      mime: mimeOverride || blob.type || 'application/octet-stream',
      image: !!image,
      size: blob.size,
      head,
    });
    const token = started.token;
    try {
      for (let offset = 0; offset < blob.size; offset += CHUNK_BYTES) {
        const slice = blob.slice(offset, offset + CHUNK_BYTES);
        await call('saveChunk', {
          token,
          offset,
          data: await blobToBase64(slice),
        });
      }
      return await call('finishSave', { token });
    } catch (err) {
      await call('abortSave', { token }).catch(() => {});
      throw err;
    }
  }

  let savingBatch = false;
  async function saveImageItems(items, loadItem) {
    if (!items || !items.length) throw new Error('No images to save');
    if (savingBatch) throw new Error('A save is already running');
    savingBatch = true;
    let saved = 0;
    try {
      for (const item of items) {
        const loaded = await loadItem(item);
        await streamBlob(loaded.blob, loaded.name, true, loaded.blob?.type);
        saved++;
      }
      return {
        message: `Saved ${saved} image${saved === 1 ? '' : 's'} to Pictures/Frame Control`,
      };
    } catch (err) {
      if (saved > 0) {
        throw new Error(`Saved ${saved} of ${items.length} images. ${err.message}`);
      }
      throw err;
    } finally {
      savingBatch = false;
    }
  }

  async function saveNonImageBlob(blobPromise, name, mime) {
    const blob = await blobPromise;
    const finished = await streamBlob(blob, name || 'Frame-download', false, mime || blob.type);
    const message = `Saved ${finished.fileName} to ${finished.location}`;
    if (typeof window.toast === 'function') window.toast(message);
    return { message, fileName: finished.fileName, location: finished.location };
  }

  function isLocalBlobHref(href) {
    if (!href || typeof href !== 'string') return false;
    try {
      const parsed = new URL(href, location.href);
      return parsed.protocol === 'blob:' && parsed.origin === location.origin;
    } catch {
      return false;
    }
  }

  function startBlobDownloadFromHref(href, downloadName, mime) {
    // Begin fetching immediately before any setTimeout(URL.revokeObjectURL, 1000) fires.
    const blobPromise = fetch(href).then((res) => {
      if (!res.ok) throw new Error(`Download failed (HTTP ${res.status})`);
      return res.blob();
    });
    return saveNonImageBlob(blobPromise, downloadName, mime);
  }

  // Intercept programmatic detached <a download href="blob:..."> clicks (used by power reports,
  // diagnostics, logs, and archive exports in the shared page).
  const anchorProto = typeof HTMLAnchorElement !== 'undefined' ? HTMLAnchorElement.prototype : null;
  if (anchorProto && typeof anchorProto.click === 'function') {
    const nativeAnchorClick = anchorProto.click;
    anchorProto.click = function frameAndroidAnchorClick() {
      const hasDownload = this.hasAttribute && (this.hasAttribute('download') || !!this.download);
      if (hasDownload && isLocalBlobHref(this.href)) {
        startBlobDownloadFromHref(this.href, this.download || 'Frame-download', '').catch((err) => {
          if (typeof window.toast === 'function') window.toast(`Download failed: ${err.message}`, true);
          else if (typeof alert === 'function') alert(`Download failed: ${err.message}`);
        });
        return;
      }
      return nativeAnchorClick.apply(this, arguments);
    };
  }

  // Also catch user taps on attached <a download href="blob:..."> links.
  document.addEventListener(
    'click',
    (event) => {
      const anchor = event.target?.closest?.('a[download]');
      if (!anchor || !isLocalBlobHref(anchor.href)) return;
      event.preventDefault();
      startBlobDownloadFromHref(anchor.href, anchor.download || 'Frame-download', '').catch((err) => {
        if (typeof window.toast === 'function') window.toast(`Download failed: ${err.message}`, true);
        else if (typeof alert === 'function') alert(`Download failed: ${err.message}`);
      });
    },
    true
  );

  window.__frameDownloadBlob = (url, suggestedName, mime) => {
    if (!isLocalBlobHref(url)) return Promise.reject(new Error('Blocked blob download origin'));
    return startBlobDownloadFromHref(url, suggestedName || 'Frame-download', mime || '');
  };

  window.frameApp = Object.freeze({
    platform: 'android',
    preferences: {
      read: () => call('preferencesRead'),
      write: (key, value) => call('preferencesWrite', { key, value }),
    },
    notify: (message, request) => call('notify', { message, request }),
    readClipboard: () => call('readClipboard'),
    writeClipboard: (value) => call('writeClipboard', value),
    setUpConnection: () => call('setUpConnection'),
    open: (what) => call('open', what),
    saveImages: (images) =>
      saveImageItems(images, async (image) => {
        if (!image || typeof image.data !== 'string') throw new Error('Invalid image payload');
        if (image.data.length > 90 * 1024 * 1024) throw new Error('Image is too large');
        const binary = atob(image.data);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        return { name: image.name || 'Frame-image.png', blob: new Blob([bytes]) };
      }),
    saveFile: (blob, name, mime) => saveNonImageBlob(Promise.resolve(blob), name, mime),
  });

  function rewriteAndroidCopy() {
    const replacements = [
      [
        'iOS may suspend phone notifications in the background.',
        'Android battery optimization may delay phone notifications in the background.',
      ],
      [
        'On iPhone and iPad, the server runs on your Frame',
        'On Android, the server runs on your Frame',
      ],
    ];
    if (!document.body || typeof document.createTreeWalker !== 'function') return;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      let text = node.nodeValue;
      if (!text) continue;
      let changed = false;
      for (const [from, to] of replacements) {
        if (text.includes(from)) {
          text = text.replace(from, to);
          changed = true;
        }
      }
      if (changed) node.nodeValue = text;
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    rewriteAndroidCopy();

    // Stream screenshots sequentially so large libraries never hit WebView message limits.
    window.saveToDevice = (items) => saveImageItems(items, async (item) => item);
    if (typeof window.shotBlob === 'function' && typeof window.act === 'function') {
      window.saveShots = (list, btn) => {
        if (!list || !list.length) return;
        return window.act(
          `Save ${list.length} screenshot${list.length === 1 ? '' : 's'}`,
          () =>
            saveImageItems(list, async (shot) => ({
              blob: await window.shotBlob(shot.id, false),
              name: shot.file,
            })),
          btn
        );
      };
    }

    // Replace the desktop-only server restart error with accurate Android reconnect copy.
    if (typeof window.api === 'function') {
      const originalApi = window.api;
      window.api = async function frameAndroidApi(...args) {
        try {
          return await originalApi.apply(this, args);
        } catch (err) {
          if (err && typeof err.message === 'string' && err.message.includes("local server isn't running")) {
            err.message = ANDROID_RECONNECT_MSG;
          }
          throw err;
        }
      };
    }
  });
})();

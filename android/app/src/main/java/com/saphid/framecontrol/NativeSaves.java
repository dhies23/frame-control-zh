package com.saphid.framecontrol;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Environment;
import android.provider.DocumentsContract;
import android.provider.MediaStore;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.Closeable;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;

/**
 * Saves both images (MediaStore Pictures/Frame Control) and non-image downloads
 * (MediaStore Downloads/Frame Control, plus SAF document fallback) using bounded
 * atomic transfers that clean up incomplete files on failure or cancellation.
 */
final class NativeSaves implements Closeable {
    static final String PICTURES_LOCATION = "Pictures/Frame Control";
    static final String DOWNLOADS_LOCATION = "Downloads/Frame Control";
    private static final int MAX_CONCURRENT_SAVES = 4;

    static final class StartedSave {
        final String token;
        final String fileName;
        final String location;

        StartedSave(String token, String fileName, String location) {
            this.token = token;
            this.fileName = fileName;
            this.location = location;
        }
    }

    static final class FinishedSave {
        final String fileName;
        final String location;

        FinishedSave(String fileName, String location) {
            this.fileName = fileName;
            this.location = location;
        }
    }

    private static final class ActiveSave {
        final SaveTransfer transfer;
        final String fileName;
        final String location;

        ActiveSave(SaveTransfer transfer, String fileName, String location) {
            this.transfer = transfer;
            this.fileName = fileName;
            this.location = location;
        }
    }

    private final ContentResolver resolver;
    private final Map<String, ActiveSave> active = new HashMap<>();
    private boolean closed;

    NativeSaves(Context context) {
        this.resolver = context.getApplicationContext().getContentResolver();
    }

    synchronized StartedSave beginBridgeSave(
            String rawName,
            String declaredMime,
            boolean image,
            long expectedSize,
            String headBase64) throws Exception {
        if (closed) throw new IllegalStateException("Save session closed");
        if (active.size() >= MAX_CONCURRENT_SAVES) {
            throw new IllegalStateException("Too many downloads running at once");
        }
        String fileName;
        String location;
        SaveTransfer transfer;
        if (image) {
            if (expectedSize < 1 || expectedSize > DownloadPolicy.MAX_IMAGE_BYTES) {
                throw new IllegalArgumentException("Image is empty or exceeds 64 MiB");
            }
            if (headBase64 == null || headBase64.length() > 64) {
                throw new IllegalArgumentException("Missing image header");
            }
            byte[] head = Base64.decode(headBase64, Base64.DEFAULT);
            DownloadPolicy.ImageFormat format = DownloadPolicy.detectImageFormat(head);
            if (format == null) {
                throw new IllegalArgumentException("Unsupported image format (PNG, JPEG, or WebP required)");
            }
            fileName = DownloadPolicy.safeImageName(rawName, format.extension);
            location = PICTURES_LOCATION;
            transfer = openImageTransfer(fileName, format.mimeType, expectedSize);
        } else {
            if (expectedSize < -1 || expectedSize > DownloadPolicy.MAX_FILE_BYTES) {
                throw new IllegalArgumentException("File exceeds 2 GiB limit");
            }
            String mime = DownloadPolicy.inferMimeType(rawName, declaredMime);
            fileName = DownloadPolicy.safeFileName(rawName, mime);
            location = DOWNLOADS_LOCATION;
            transfer = openDownloadTransfer(fileName, mime, expectedSize);
        }
        String token = UUID.randomUUID().toString();
        active.put(token, new ActiveSave(transfer, fileName, location));
        return new StartedSave(token, fileName, location);
    }

    synchronized void appendChunk(String token, long offset, String base64Chunk) throws Exception {
        ActiveSave save = requireSave(token);
        try {
            save.transfer.appendBase64(offset, base64Chunk);
        } catch (Exception e) {
            active.remove(token);
            throw e;
        }
    }

    synchronized FinishedSave finishSave(String token) throws Exception {
        ActiveSave save = requireSave(token);
        try {
            save.transfer.finish();
            return new FinishedSave(save.fileName, save.location);
        } finally {
            active.remove(token);
        }
    }

    synchronized void abortSave(String token) {
        ActiveSave save = active.remove(token);
        if (save != null) {
            save.transfer.close();
        }
    }

    /** Opens a MediaStore Downloads transfer directly for loopback HTTP streaming downloads. */
    SaveTransfer openDownloadTransfer(String safeName, String mimeType, long expectedBytes) throws Exception {
        ContentValues values = new ContentValues();
        values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
        values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
        values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/Frame Control");
        values.put(MediaStore.Downloads.IS_PENDING, 1);
        Uri uri = resolver.insert(MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), values);
        if (uri == null) throw new IllegalStateException("Could not create download in Downloads/Frame Control");
        return openMediaStoreTransfer(uri, MediaStore.Downloads.IS_PENDING, expectedBytes, DownloadPolicy.MAX_FILE_BYTES);
    }

    /** Opens a SAF document transfer (used if a user chooses an explicit SAF destination). */
    SaveTransfer openDocumentTransfer(Uri documentUri, long expectedBytes) throws Exception {
        if (documentUri == null) throw new IllegalArgumentException("No destination document selected");
        OutputStream out = resolver.openOutputStream(documentUri, "wt");
        if (out == null) {
            discardDocument(documentUri);
            throw new IllegalStateException("Could not open selected destination");
        }
        return new SaveTransfer(
                out,
                expectedBytes,
                DownloadPolicy.MAX_FILE_BYTES,
                null,
                () -> discardDocument(documentUri));
    }

    /** Backwards-compatible batch image save for direct window.frameApp.saveImages calls. */
    JSONObject saveImagesBatch(JSONArray images) throws Exception {
        if (images == null || images.length() == 0) {
            throw new IllegalArgumentException("No images to save");
        }
        int saved = 0;
        for (int index = 0; index < images.length(); index++) {
            JSONObject image = images.getJSONObject(index);
            String encoded = image.getString("data");
            if (encoded.length() > 90_000_000) {
                throw new IllegalArgumentException("Image is too large");
            }
            byte[] bytes = Base64.decode(encoded, Base64.DEFAULT);
            DownloadPolicy.ImageFormat format = DownloadPolicy.detectImageFormat(bytes);
            if (format == null) {
                throw new IllegalArgumentException("Unsupported image format (PNG, JPEG, or WebP required)");
            }
            String fallbackName = "Frame Control " + System.currentTimeMillis() + "-" + index + "." + format.extension;
            String rawName = image.optString("name", fallbackName);
            if (rawName.trim().isEmpty()) rawName = fallbackName;
            String safeName = DownloadPolicy.safeImageName(rawName, format.extension);
            try (SaveTransfer transfer = openImageTransfer(safeName, format.mimeType, bytes.length)) {
                int offset = 0;
                while (offset < bytes.length) {
                    int len = Math.min(DownloadPolicy.CHUNK_BYTES, bytes.length - offset);
                    transfer.appendBytes(offset, bytes, offset, len);
                    offset += len;
                }
                transfer.finish();
                saved++;
            }
        }
        return new JSONObject().put("message",
                "Saved " + saved + " image" + (saved == 1 ? "" : "s") + " to " + PICTURES_LOCATION);
    }

    private SaveTransfer openImageTransfer(String safeName, String mimeType, long expectedBytes) throws Exception {
        ContentValues values = new ContentValues();
        values.put(MediaStore.Images.Media.DISPLAY_NAME, safeName);
        values.put(MediaStore.Images.Media.MIME_TYPE, mimeType);
        values.put(MediaStore.Images.Media.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/Frame Control");
        values.put(MediaStore.Images.Media.IS_PENDING, 1);
        Uri uri = resolver.insert(MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), values);
        if (uri == null) throw new IllegalStateException("Could not create image in Pictures/Frame Control");
        return openMediaStoreTransfer(uri, MediaStore.Images.Media.IS_PENDING, expectedBytes, DownloadPolicy.MAX_IMAGE_BYTES);
    }

    private SaveTransfer openMediaStoreTransfer(Uri uri, String pendingColumn, long expectedBytes, long maxBytes) throws Exception {
        try {
            OutputStream out = resolver.openOutputStream(uri, "wt");
            if (out == null) {
                resolver.delete(uri, null, null);
                throw new IllegalStateException("Could not open destination stream");
            }
            return new SaveTransfer(
                    out,
                    expectedBytes,
                    maxBytes,
                    () -> {
                        ContentValues publish = new ContentValues();
                        publish.put(pendingColumn, 0);
                        if (resolver.update(uri, publish, null, null) <= 0) {
                            throw new IllegalStateException("Could not publish saved file");
                        }
                    },
                    () -> {
                        try { resolver.delete(uri, null, null); } catch (Exception ignored) {}
                    });
        } catch (Exception e) {
            try { resolver.delete(uri, null, null); } catch (Exception ignored) {}
            throw e;
        }
    }

    private void discardDocument(Uri uri) {
        try {
            DocumentsContract.deleteDocument(resolver, uri);
        } catch (Exception ignored) {}
    }

    private ActiveSave requireSave(String token) {
        if (closed) throw new IllegalStateException("Save session closed");
        ActiveSave save = token == null ? null : active.get(token);
        if (save == null) throw new IllegalStateException("No active save for token");
        return save;
    }

    @Override
    public synchronized void close() {
        closed = true;
        for (ActiveSave save : new ArrayList<>(active.values())) {
            save.transfer.close();
        }
        active.clear();
    }
}

package com.saphid.framecontrol;

import java.io.Closeable;
import java.io.OutputStream;
import java.util.Base64;

/**
 * Bounded sequential writer for chunked downloads. Automatically closes and discards
 * its incomplete destination on any error, out-of-order chunk, or abort.
 */
final class SaveTransfer implements Closeable {
    private final OutputStream output;
    private final long expectedBytes;
    private final long maxBytes;
    private final Runnable onCommit;
    private final Runnable onDiscard;
    private long written;
    private boolean finished;

    SaveTransfer(OutputStream output, long expectedBytes, long maxBytes, Runnable onCommit, Runnable onDiscard) {
        if (output == null) throw new IllegalArgumentException("Output stream is required");
        if (maxBytes <= 0 || maxBytes > DownloadPolicy.MAX_FILE_BYTES) {
            throw new IllegalArgumentException("Invalid max save size");
        }
        if (expectedBytes < -1 || expectedBytes > maxBytes) {
            throw new IllegalArgumentException("File exceeds maximum allowed size");
        }
        this.output = output;
        this.expectedBytes = expectedBytes;
        this.maxBytes = maxBytes;
        this.onCommit = onCommit;
        this.onDiscard = onDiscard;
    }

    synchronized void appendBase64(long offset, String base64Chunk) throws Exception {
        if (finished) throw new IllegalStateException("Save is closed");
        try {
            if (base64Chunk == null) throw new IllegalArgumentException("Missing chunk data");
            int maxEncoded = ((DownloadPolicy.CHUNK_BYTES + 2) / 3) * 4;
            if (base64Chunk.length() > maxEncoded) {
                throw new IllegalArgumentException("Save chunk too large");
            }
            byte[] decoded = Base64.getDecoder().decode(base64Chunk);
            appendBytes(offset, decoded, 0, decoded.length);
        } catch (Exception e) {
            close();
            throw e;
        }
    }

    synchronized void appendBytes(long offset, byte[] data, int start, int length) throws Exception {
        if (finished) throw new IllegalStateException("Save is closed");
        try {
            if (data == null || start < 0 || length < 0 || start + length > data.length) {
                throw new IllegalArgumentException("Invalid chunk bounds");
            }
            if (offset != written) {
                throw new IllegalArgumentException("Out-of-order save chunk");
            }
            if (length > DownloadPolicy.CHUNK_BYTES) {
                throw new IllegalArgumentException("Save chunk too large");
            }
            if (written + length > maxBytes) {
                throw new IllegalArgumentException("File exceeds maximum allowed size");
            }
            if (expectedBytes >= 0 && written + length > expectedBytes) {
                throw new IllegalArgumentException("Save exceeded expected byte length");
            }
            if (length > 0) {
                output.write(data, start, length);
                written += length;
            }
        } catch (Exception e) {
            close();
            throw e;
        }
    }

    synchronized long bytesWritten() {
        return written;
    }

    synchronized void finish() throws Exception {
        if (finished) throw new IllegalStateException("Save is closed");
        boolean committed = false;
        try {
            if (expectedBytes >= 0 && written != expectedBytes) {
                throw new IllegalStateException("Save interrupted (" + written + " of " + expectedBytes + " bytes)");
            }
            output.flush();
            output.close();
            if (onCommit != null) onCommit.run();
            finished = true;
            committed = true;
        } finally {
            if (!committed) close();
        }
    }

    @Override
    public synchronized void close() {
        if (finished) return;
        finished = true;
        try { output.close(); } catch (Exception ignored) {}
        if (onDiscard != null) {
            try { onDiscard.run(); } catch (Exception ignored) {}
        }
    }
}

package com.saphid.framecontrol;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;

/**
 * Streams downloads from the active loopback SSH tunnel while verifying the
 * target origin before every hop so the X-Frame-UI session key never leaks.
 */
final class TunnelDownloader {
    private static final int MAX_REDIRECTS = 3;
    private static final int CONNECT_TIMEOUT_MS = 8_000;
    private static final int READ_TIMEOUT_MS = 20_000;

    interface ActiveCheck {
        boolean isActive();
    }

    interface SinkOpener {
        SaveTransfer open(String fileName, String mimeType, long contentLength) throws Exception;
    }

    static final class Result {
        final String fileName;
        final String mimeType;
        final long bytesWritten;

        Result(String fileName, String mimeType, long bytesWritten) {
            this.fileName = fileName;
            this.mimeType = mimeType;
            this.bytesWritten = bytesWritten;
        }
    }

    private TunnelDownloader() {}

    static Result download(
            String rawUrl,
            String suggestedName,
            String declaredMime,
            OriginPolicy policy,
            String sessionKey,
            ActiveCheck active,
            SinkOpener opener) throws Exception {
        if (policy == null) throw new IllegalArgumentException("Origin policy is required");
        if (sessionKey == null || sessionKey.isEmpty()) throw new IllegalStateException("Missing session key");
        if (opener == null) throw new IllegalArgumentException("Sink opener is required");

        URI target = URI.create(rawUrl);
        for (int hop = 0; hop <= MAX_REDIRECTS; hop++) {
            if (!policy.isLocalTunnelUri(target)) {
                throw new SecurityException("Blocked download outside the active Frame tunnel");
            }
            if (active != null && !active.isActive()) {
                throw new IllegalStateException("Download cancelled");
            }
            HttpURLConnection conn = (HttpURLConnection) target.toURL().openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("X-Frame-UI", sessionKey);
            try {
                int status = conn.getResponseCode();
                if (status >= 300 && status <= 399) {
                    if (hop >= MAX_REDIRECTS) {
                        throw new IllegalStateException("Too many download redirects");
                    }
                    String location = conn.getHeaderField("Location");
                    if (location == null || location.trim().isEmpty()) {
                        throw new IllegalStateException("Download redirect had no destination");
                    }
                    target = target.resolve(location.trim());
                    continue;
                }
                if (status < 200 || status >= 300) {
                    throw new IllegalStateException("Download failed (HTTP " + status + ")");
                }
                long expected = conn.getContentLengthLong();
                if (expected > DownloadPolicy.MAX_FILE_BYTES) {
                    throw new IllegalArgumentException("File exceeds 2 GiB limit");
                }
                String dispositionName = DownloadPolicy.parseContentDispositionFileName(
                        conn.getHeaderField("Content-Disposition"));
                String pathName = extractPathFileName(target.getPath());
                String rawName = firstNonEmpty(dispositionName, suggestedName, pathName);
                String responseMime = conn.getContentType();
                String mime = DownloadPolicy.inferMimeType(rawName,
                        responseMime != null && !responseMime.trim().isEmpty() ? responseMime : declaredMime);
                String safeName = DownloadPolicy.safeFileName(rawName, mime);

                try (SaveTransfer transfer = opener.open(safeName, mime, expected);
                     InputStream input = conn.getInputStream()) {
                    byte[] buffer = new byte[DownloadPolicy.CHUNK_BYTES];
                    long offset = 0;
                    while (true) {
                        if (active != null && !active.isActive()) {
                            throw new IllegalStateException("Download cancelled");
                        }
                        int read = input.read(buffer);
                        if (read < 0) break;
                        if (read == 0) continue;
                        transfer.appendBytes(offset, buffer, 0, read);
                        offset += read;
                    }
                    transfer.finish();
                    return new Result(safeName, mime, transfer.bytesWritten());
                }
            } finally {
                conn.disconnect();
            }
        }
        throw new IllegalStateException("Too many download redirects");
    }

    private static String extractPathFileName(String path) {
        if (path == null || path.isEmpty()) return null;
        int slash = path.lastIndexOf('/');
        String tail = slash >= 0 ? path.substring(slash + 1) : path;
        return tail.trim().isEmpty() ? null : tail.trim();
    }

    private static String firstNonEmpty(String... candidates) {
        for (String candidate : candidates) {
            if (candidate != null && !candidate.trim().isEmpty()) {
                return candidate.trim();
            }
        }
        return null;
    }
}

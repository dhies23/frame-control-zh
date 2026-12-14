package com.saphid.framecontrol;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public final class TunnelDownloaderTest {
    @Test public void streamsAuthenticatedNonImageDownloadWithContentDisposition() throws Exception {
        byte[] payload = "{\"battery\":92,\"thermal\":\"ok\"}\n".getBytes(StandardCharsets.UTF_8);
        AtomicReference<String> seenKey = new AtomicReference<>();
        try (TinyHttpServer server = new TinyHttpServer((path, headers, out) -> {
            seenKey.set(headers.get("x-frame-ui"));
            String head = "HTTP/1.1 200 OK\r\n"
                    + "Content-Type: application/json\r\n"
                    + "Content-Disposition: attachment; filename=\"frame-logs-1.json\"\r\n"
                    + "Content-Length: " + payload.length + "\r\n"
                    + "Connection: close\r\n\r\n";
            out.write(head.getBytes(StandardCharsets.US_ASCII));
            out.write(payload);
        })) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            AtomicInteger commits = new AtomicInteger();
            AtomicInteger discards = new AtomicInteger();

            TunnelDownloader.Result result = TunnelDownloader.download(
                    "http://127.0.0.1:" + server.port() + "/api/logs/export",
                    "fallback.bin",
                    "application/octet-stream",
                    new OriginPolicy(server.port()),
                    "secret-ui-key",
                    () -> true,
                    (name, mime, len) -> new SaveTransfer(
                            out, len, DownloadPolicy.MAX_FILE_BYTES, commits::incrementAndGet, discards::incrementAndGet));

            assertEquals("secret-ui-key", seenKey.get());
            assertEquals("frame-logs-1.json", result.fileName);
            assertEquals("application/json", result.mimeType);
            assertEquals(payload.length, result.bytesWritten);
            assertEquals(1, commits.get());
            assertEquals(0, discards.get());
            assertArrayEquals(payload, out.toByteArray());
        }
    }

    @Test public void followsSameOriginRedirectInsideActiveTunnel() throws Exception {
        byte[] payload = "archive-bytes".getBytes(StandardCharsets.UTF_8);
        try (TinyHttpServer server = new TinyHttpServer((path, headers, out) -> {
            if ("/start".equals(path)) {
                String head = "HTTP/1.1 302 Found\r\n"
                        + "Location: /files/backup.tar.gz\r\n"
                        + "Content-Length: 0\r\n"
                        + "Connection: close\r\n\r\n";
                out.write(head.getBytes(StandardCharsets.US_ASCII));
            } else {
                String head = "HTTP/1.1 200 OK\r\n"
                        + "Content-Type: application/gzip\r\n"
                        + "Content-Length: " + payload.length + "\r\n"
                        + "Connection: close\r\n\r\n";
                out.write(head.getBytes(StandardCharsets.US_ASCII));
                out.write(payload);
            }
        })) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            TunnelDownloader.Result result = TunnelDownloader.download(
                    "http://127.0.0.1:" + server.port() + "/start",
                    null,
                    null,
                    new OriginPolicy(server.port()),
                    "secret-ui-key",
                    () -> true,
                    (name, mime, len) -> new SaveTransfer(
                            out, len, DownloadPolicy.MAX_FILE_BYTES, null, null));

            assertEquals("backup.tar.gz", result.fileName);
            assertEquals("application/gzip", result.mimeType);
            assertArrayEquals(payload, out.toByteArray());
        }
    }

    @Test public void blocksRedirectOutsideTunnelWithoutLeakingSessionKey() throws Exception {
        AtomicReference<String> leakedKey = new AtomicReference<>();
        try (TinyHttpServer external = new TinyHttpServer((path, headers, out) -> {
            leakedKey.set(headers.get("x-frame-ui"));
            out.write("HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    .getBytes(StandardCharsets.US_ASCII));
        });
             TinyHttpServer tunnel = new TinyHttpServer((path, headers, out) -> {
                 String head = "HTTP/1.1 302 Found\r\n"
                         + "Location: http://127.0.0.1:" + external.port() + "/steal\r\n"
                         + "Content-Length: 0\r\n"
                         + "Connection: close\r\n\r\n";
                 out.write(head.getBytes(StandardCharsets.US_ASCII));
             })) {
            try {
                TunnelDownloader.download(
                        "http://127.0.0.1:" + tunnel.port() + "/redirect",
                        "file.zip",
                        "application/zip",
                        new OriginPolicy(tunnel.port()),
                        "never-leak-this-key",
                        () -> true,
                        (name, mime, len) -> new SaveTransfer(
                                new ByteArrayOutputStream(), len, DownloadPolicy.MAX_FILE_BYTES, null, null));
                fail("Expected cross-port redirect to be blocked");
            } catch (SecurityException expected) {
                assertTrue(expected.getMessage().contains("Blocked download"));
            }
            assertNull("Session key must never reach another port", leakedKey.get());
        }
    }

    @Test public void cancelsMidStreamAndDiscardsIncompleteFile() throws Exception {
        byte[] payload = new byte[512 * 1024];
        try (TinyHttpServer server = new TinyHttpServer((path, headers, out) -> {
            String head = "HTTP/1.1 200 OK\r\n"
                    + "Content-Type: video/mp4\r\n"
                    + "Content-Length: " + payload.length + "\r\n"
                    + "Connection: close\r\n\r\n";
            out.write(head.getBytes(StandardCharsets.US_ASCII));
            out.write(payload);
        })) {
            AtomicInteger checks = new AtomicInteger();
            AtomicBoolean discarded = new AtomicBoolean(false);
            try {
                TunnelDownloader.download(
                        "http://127.0.0.1:" + server.port() + "/clip.mp4",
                        "clip.mp4",
                        "video/mp4",
                        new OriginPolicy(server.port()),
                        "secret-key",
                        () -> checks.incrementAndGet() <= 2,
                        (name, mime, len) -> new SaveTransfer(
                                new ByteArrayOutputStream(), len, DownloadPolicy.MAX_FILE_BYTES,
                                null, () -> discarded.set(true)));
                fail("Expected cancellation");
            } catch (IllegalStateException expected) {
                assertTrue(expected.getMessage().contains("cancelled"));
            }
            assertTrue(discarded.get());
        }
    }

    private interface Handler {
        void handle(String path, Map<String, String> headers, OutputStream out) throws Exception;
    }

    private static final class TinyHttpServer implements Closeable {
        private final ServerSocket socket;
        private final Thread thread;
        private volatile boolean open = true;

        TinyHttpServer(Handler handler) throws Exception {
            socket = new ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"));
            thread = new Thread(() -> {
                while (open) {
                    try (Socket client = socket.accept()) {
                        BufferedReader reader = new BufferedReader(
                                new InputStreamReader(client.getInputStream(), StandardCharsets.US_ASCII));
                        String requestLine = reader.readLine();
                        if (requestLine == null) continue;
                        String[] parts = requestLine.split(" ");
                        String path = parts.length > 1 ? parts[1] : "/";
                        Map<String, String> headers = new HashMap<>();
                        String line;
                        while ((line = reader.readLine()) != null && !line.isEmpty()) {
                            int colon = line.indexOf(':');
                            if (colon > 0) {
                                headers.put(
                                        line.substring(0, colon).trim().toLowerCase(Locale.ROOT),
                                        line.substring(colon + 1).trim());
                            }
                        }
                        OutputStream out = client.getOutputStream();
                        handler.handle(path, headers, out);
                        out.flush();
                    } catch (Exception ignored) {
                        if (!open) break;
                    }
                }
            }, "tiny-http-test");
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return socket.getLocalPort(); }

        @Override public void close() {
            open = false;
            try { socket.close(); } catch (Exception ignored) {}
        }
    }
}

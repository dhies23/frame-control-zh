package com.saphid.framecontrol;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;

import org.junit.Test;

import java.nio.charset.StandardCharsets;

public final class DownloadPolicyTest {
    @Test public void sanitizesDangerousFilenamesAndPreservesExtensions() {
        assertEquals("frame-power-12.html", DownloadPolicy.safeFileName("../../frame-power-12.html", "text/html"));
        assertEquals("clip-1.mp4", DownloadPolicy.safeFileName("C:\\Users\\alex\\clip:1.mp4", "video/mp4"));
        assertEquals("hidden.log", DownloadPolicy.safeFileName("...hidden.log", "text/plain"));
        assertEquals("Frame-download.json", DownloadPolicy.safeFileName("   ..   ", "application/json"));
        assertEquals("Frame-download", DownloadPolicy.safeFileName("", null));

        StringBuilder longBase = new StringBuilder();
        for (int i = 0; i < 150; i++) longBase.append('a');
        String capped = DownloadPolicy.safeFileName(longBase + ".tar.gz", "application/gzip");
        assertEquals(DownloadPolicy.MAX_NAME_LENGTH, capped.length());
        assertEquals(".gz", capped.substring(capped.length() - 3));
    }

    @Test public void infersNonImageMimeTypesFromExtensions() {
        assertEquals("text/html", DownloadPolicy.inferMimeType("report.html", null));
        assertEquals("application/json", DownloadPolicy.inferMimeType("doctor.json", "application/octet-stream"));
        assertEquals("text/csv", DownloadPolicy.inferMimeType("power.csv", ""));
        assertEquals("text/plain", DownloadPolicy.inferMimeType("server.log", null));
        assertEquals("video/mp4", DownloadPolicy.inferMimeType("clip.mp4", null));
        assertEquals("video/x-matroska", DownloadPolicy.inferMimeType("capture.mkv", null));
        assertEquals("application/vnd.android.package-archive", DownloadPolicy.inferMimeType("game.apk", null));
        assertEquals("application/zip", DownloadPolicy.inferMimeType("backup.zip", null));
        assertEquals("application/gzip", DownloadPolicy.inferMimeType("archive.tar.gz", null));
        assertEquals("text/csv", DownloadPolicy.inferMimeType("unknown", "text/csv; charset=utf-8"));
        assertEquals("application/octet-stream", DownloadPolicy.inferMimeType("data.bin", null));
    }

    @Test public void detectsPngJpegAndWebpAndRejectsNonImages() {
        DownloadPolicy.ImageFormat png = DownloadPolicy.detectImageFormat(
                new byte[]{(byte) 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00});
        assertNotNull(png);
        assertEquals("image/png", png.mimeType);
        assertEquals("png", png.extension);

        DownloadPolicy.ImageFormat jpg = DownloadPolicy.detectImageFormat(
                new byte[]{(byte) 0xFF, (byte) 0xD8, (byte) 0xFF, (byte) 0xE0});
        assertNotNull(jpg);
        assertEquals("image/jpeg", jpg.mimeType);
        assertEquals("jpg", jpg.extension);

        DownloadPolicy.ImageFormat webp = DownloadPolicy.detectImageFormat(
                "RIFF1234WEBPxxxx".getBytes(StandardCharsets.US_ASCII));
        assertNotNull(webp);
        assertEquals("image/webp", webp.mimeType);
        assertEquals("webp", webp.extension);

        assertNull(DownloadPolicy.detectImageFormat("<html>not an image</html>".getBytes(StandardCharsets.UTF_8)));
        assertNull(DownloadPolicy.detectImageFormat(new byte[]{0x50, 0x4B, 0x03, 0x04}));
        assertNull(DownloadPolicy.detectImageFormat(new byte[]{0x01, 0x02}));
    }

    @Test public void parsesContentDispositionHeaders() {
        assertEquals("frame-power-99.html",
                DownloadPolicy.parseContentDispositionFileName("attachment; filename=\"frame-power-99.html\""));
        assertEquals("capture clip.mp4",
                DownloadPolicy.parseContentDispositionFileName("attachment; filename*=UTF-8''capture%20clip.mp4"));
        assertEquals("logs.txt",
                DownloadPolicy.parseContentDispositionFileName("attachment; filename=logs.txt; size=123"));
        assertNull(DownloadPolicy.parseContentDispositionFileName("inline"));
    }
}

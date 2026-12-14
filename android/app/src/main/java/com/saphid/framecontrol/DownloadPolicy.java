package com.saphid.framecontrol;

import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Pure-Java filename sanitization, MIME inference, Content-Disposition parsing,
 * and image format validation for both image and non-image downloads.
 */
final class DownloadPolicy {
    static final int CHUNK_BYTES = 192 * 1024;
    static final long MAX_IMAGE_BYTES = 64L * 1024 * 1024;
    static final long MAX_FILE_BYTES = 2L * 1024 * 1024 * 1024;
    static final int MAX_NAME_LENGTH = 120;

    private static final Pattern DISPOSITION_STAR =
            Pattern.compile("(?i)filename\\*\\s*=\\s*(?:UTF-8''|utf-8'')([^;\\r\\n]+)");
    private static final Pattern DISPOSITION_QUOTED =
            Pattern.compile("(?i)filename\\s*=\\s*\"([^\"]+)\"");
    private static final Pattern DISPOSITION_BARE =
            Pattern.compile("(?i)filename\\s*=\\s*([^;\\r\\n]+)");

    private static final Map<String, String> EXT_TO_MIME;
    private static final Map<String, String> MIME_TO_EXT;

    static {
        Map<String, String> ext = new HashMap<>();
        ext.put("html", "text/html");
        ext.put("htm", "text/html");
        ext.put("json", "application/json");
        ext.put("csv", "text/csv");
        ext.put("txt", "text/plain");
        ext.put("log", "text/plain");
        ext.put("xml", "application/xml");
        ext.put("pdf", "application/pdf");
        ext.put("mp4", "video/mp4");
        ext.put("m4v", "video/mp4");
        ext.put("mkv", "video/x-matroska");
        ext.put("webm", "video/webm");
        ext.put("mov", "video/quicktime");
        ext.put("mp3", "audio/mpeg");
        ext.put("wav", "audio/wav");
        ext.put("apk", "application/vnd.android.package-archive");
        ext.put("xapk", "application/octet-stream");
        ext.put("apks", "application/zip");
        ext.put("apkm", "application/octet-stream");
        ext.put("obb", "application/octet-stream");
        ext.put("zip", "application/zip");
        ext.put("tar", "application/x-tar");
        ext.put("gz", "application/gzip");
        ext.put("tgz", "application/gzip");
        ext.put("7z", "application/x-7z-compressed");
        ext.put("png", "image/png");
        ext.put("jpg", "image/jpeg");
        ext.put("jpeg", "image/jpeg");
        ext.put("webp", "image/webp");
        EXT_TO_MIME = Collections.unmodifiableMap(ext);

        Map<String, String> mime = new HashMap<>();
        mime.put("text/html", "html");
        mime.put("application/json", "json");
        mime.put("text/csv", "csv");
        mime.put("text/plain", "txt");
        mime.put("application/pdf", "pdf");
        mime.put("video/mp4", "mp4");
        mime.put("video/x-matroska", "mkv");
        mime.put("video/webm", "webm");
        mime.put("video/quicktime", "mov");
        mime.put("application/vnd.android.package-archive", "apk");
        mime.put("application/zip", "zip");
        mime.put("application/gzip", "gz");
        mime.put("image/png", "png");
        mime.put("image/jpeg", "jpg");
        mime.put("image/webp", "webp");
        MIME_TO_EXT = Collections.unmodifiableMap(mime);
    }

    private DownloadPolicy() {}

    static final class ImageFormat {
        final String mimeType;
        final String extension;

        ImageFormat(String mimeType, String extension) {
            this.mimeType = mimeType;
            this.extension = extension;
        }
    }

    /** Detects PNG, JPEG, or WebP from leading file bytes; returns null otherwise. */
    static ImageFormat detectImageFormat(byte[] head) {
        if (head == null) return null;
        if (head.length >= 8
                && head[0] == (byte) 0x89 && head[1] == 0x50 && head[2] == 0x4E && head[3] == 0x47
                && head[4] == 0x0D && head[5] == 0x0A && head[6] == 0x1A && head[7] == 0x0A) {
            return new ImageFormat("image/png", "png");
        }
        if (head.length >= 3
                && head[0] == (byte) 0xFF && head[1] == (byte) 0xD8 && head[2] == (byte) 0xFF) {
            return new ImageFormat("image/jpeg", "jpg");
        }
        if (head.length >= 12
                && head[0] == 'R' && head[1] == 'I' && head[2] == 'F' && head[3] == 'F'
                && head[8] == 'W' && head[9] == 'E' && head[10] == 'B' && head[11] == 'P') {
            return new ImageFormat("image/webp", "webp");
        }
        return null;
    }

    /** Extracts a filename from an HTTP Content-Disposition header, or null if absent. */
    static String parseContentDispositionFileName(String header) {
        if (header == null || header.trim().isEmpty()) return null;
        Matcher star = DISPOSITION_STAR.matcher(header);
        if (star.find()) {
            String raw = star.group(1).trim();
            try {
                String decoded = URLDecoder.decode(raw, StandardCharsets.UTF_8.name());
                if (!decoded.trim().isEmpty()) return decoded;
            } catch (Exception ignored) {
                if (!raw.isEmpty()) return raw;
            }
        }
        Matcher quoted = DISPOSITION_QUOTED.matcher(header);
        if (quoted.find()) {
            String raw = quoted.group(1).trim();
            if (!raw.isEmpty()) return raw;
        }
        Matcher bare = DISPOSITION_BARE.matcher(header);
        if (bare.find()) {
            String raw = bare.group(1).trim();
            if (!raw.isEmpty()) return raw;
        }
        return null;
    }

    /** Produces a safe Android display name with no path separators, control chars, or dot-traversal. */
    static String safeFileName(String rawName, String mimeType) {
        String name = rawName == null ? "" : rawName;
        int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        if (slash >= 0) {
            name = name.substring(slash + 1);
        }
        StringBuilder cleaned = new StringBuilder(name.length());
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (c < 0x20 || c == 0x7F || c == '<' || c == '>' || c == ':'
                    || c == '"' || c == '/' || c == '\\' || c == '|' || c == '?' || c == '*') {
                cleaned.append('-');
            } else {
                cleaned.append(c);
            }
        }
        String sanitized = cleaned.toString().trim();
        while (sanitized.startsWith(".")) {
            sanitized = sanitized.substring(1).trim();
        }
        if (sanitized.isEmpty() || ".".equals(sanitized) || "..".equals(sanitized)) {
            sanitized = "Frame-download";
            String ext = extensionForMime(mimeType);
            if (ext != null) {
                sanitized = sanitized + "." + ext;
            }
        }
        if (sanitized.length() > MAX_NAME_LENGTH) {
            int dot = sanitized.lastIndexOf('.');
            if (dot > 0 && dot >= sanitized.length() - 12) {
                String ext = sanitized.substring(dot);
                sanitized = sanitized.substring(0, MAX_NAME_LENGTH - ext.length()) + ext;
            } else {
                sanitized = sanitized.substring(0, MAX_NAME_LENGTH);
            }
        }
        return sanitized;
    }

    /** Replaces or appends an image extension so MediaStore display name matches verified bytes. */
    static String safeImageName(String rawName, String extension) {
        String base = safeFileName(rawName, "image/" + ("jpg".equals(extension) ? "jpeg" : extension));
        int dot = base.lastIndexOf('.');
        String stem = dot > 0 ? base.substring(0, dot) : base;
        if (stem.isEmpty()) stem = "Frame-image";
        String candidate = stem + "." + extension;
        if (candidate.length() > MAX_NAME_LENGTH) {
            candidate = stem.substring(0, MAX_NAME_LENGTH - extension.length() - 1) + "." + extension;
        }
        return candidate;
    }

    /** Infers a clean MIME type from the filename when the declared type is missing or generic. */
    static String inferMimeType(String fileName, String declaredMime) {
        String cleanDeclared = normalizeMime(declaredMime);
        if (cleanDeclared != null && !"application/octet-stream".equals(cleanDeclared)) {
            return cleanDeclared;
        }
        if (fileName != null) {
            int dot = fileName.lastIndexOf('.');
            if (dot >= 0 && dot < fileName.length() - 1) {
                String ext = fileName.substring(dot + 1).toLowerCase(Locale.ROOT);
                String mapped = EXT_TO_MIME.get(ext);
                if (mapped != null) return mapped;
            }
        }
        return cleanDeclared != null ? cleanDeclared : "application/octet-stream";
    }

    private static String extensionForMime(String mimeType) {
        String clean = normalizeMime(mimeType);
        return clean == null ? null : MIME_TO_EXT.get(clean);
    }

    private static String normalizeMime(String mimeType) {
        if (mimeType == null) return null;
        int semi = mimeType.indexOf(';');
        String base = (semi >= 0 ? mimeType.substring(0, semi) : mimeType).trim().toLowerCase(Locale.ROOT);
        if (base.isEmpty() || !base.contains("/")) return null;
        return base;
    }
}

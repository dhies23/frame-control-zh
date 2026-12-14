package com.saphid.framecontrol;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Normalizes WebView file chooser filters, resolves safe SAF MIME types, deduplicates
 * multi-file selections, and walks Storage Access Framework folder trees with strict bounds.
 */
final class FilePickerPolicy {
    static final int MAX_TREE_FILES = 256;
    static final int MAX_TREE_DEPTH = 16;

    private static final Map<String, String> STANDARD_EXT_TO_MIME;

    static {
        Map<String, String> m = new HashMap<>();
        m.put(".png", "image/png");
        m.put(".jpg", "image/jpeg");
        m.put(".jpeg", "image/jpeg");
        m.put(".webp", "image/webp");
        m.put(".gif", "image/gif");
        m.put(".mp4", "video/mp4");
        m.put(".m4v", "video/mp4");
        m.put(".webm", "video/webm");
        m.put(".mkv", "video/x-matroska");
        m.put(".mov", "video/quicktime");
        m.put(".mp3", "audio/mpeg");
        m.put(".wav", "audio/wav");
        m.put(".ogg", "audio/ogg");
        m.put(".pdf", "application/pdf");
        m.put(".txt", "text/plain");
        m.put(".json", "application/json");
        m.put(".csv", "text/csv");
        m.put(".html", "text/html");
        STANDARD_EXT_TO_MIME = Collections.unmodifiableMap(m);
    }

    private FilePickerPolicy() {}

    static final class TreeNode {
        final String documentId;
        final String displayName;
        final String mimeType;
        final boolean directory;
        final long size;

        TreeNode(String documentId, String displayName, String mimeType, boolean directory, long size) {
            this.documentId = documentId;
            this.displayName = displayName;
            this.mimeType = mimeType;
            this.directory = directory;
            this.size = size;
        }
    }

    interface TreeReader {
        List<TreeNode> listChildren(String documentId);
    }

    static final class TreeResult {
        final List<String> documentIds;
        final boolean truncated;

        TreeResult(List<String> documentIds, boolean truncated) {
            this.documentIds = Collections.unmodifiableList(documentIds);
            this.truncated = truncated;
        }
    }

    /** Splits and normalizes WebView FileChooserParams.getAcceptTypes() entries. */
    static List<String> normalizeAcceptTokens(String[] rawAcceptTypes) {
        if (rawAcceptTypes == null || rawAcceptTypes.length == 0) {
            return Collections.emptyList();
        }
        LinkedHashSet<String> tokens = new LinkedHashSet<>();
        for (String entry : rawAcceptTypes) {
            if (entry == null) continue;
            for (String part : entry.split(",")) {
                String clean = part.trim().toLowerCase(Locale.ROOT);
                if (!clean.isEmpty()) {
                    tokens.add(clean);
                }
            }
        }
        return Collections.unmodifiableList(new ArrayList<>(tokens));
    }

    /**
     * Resolves SAF EXTRA_MIME_TYPES only when every accept token maps cleanly to a standard
     * Android MIME type. Custom extensions (.apk, .obb, .xapk, .apks, .apkm, .exe, .splat, .zip)
     * return an empty array so the picker opens with {@code * / *} and never greys them out.
     */
    static String[] resolveSafMimeTypes(List<String> acceptTokens) {
        if (acceptTokens == null || acceptTokens.isEmpty()) {
            return new String[0];
        }
        LinkedHashSet<String> mimes = new LinkedHashSet<>();
        for (String token : acceptTokens) {
            if ("*/*".equals(token) || "*".equals(token)) {
                return new String[0];
            }
            if (token.startsWith(".")) {
                String mapped = STANDARD_EXT_TO_MIME.get(token);
                if (mapped == null) {
                    return new String[0];
                }
                mimes.add(mapped);
            } else if (token.contains("/") && !token.contains(" ")) {
                mimes.add(token);
            } else {
                return new String[0];
            }
        }
        return mimes.toArray(new String[0]);
    }

    /** Checks whether a file inside a chosen SAF folder matches the requested accept filters. */
    static boolean matchesAccept(String displayName, String mimeType, List<String> acceptTokens) {
        if (acceptTokens == null || acceptTokens.isEmpty()) {
            return true;
        }
        String lowerName = displayName == null ? "" : displayName.toLowerCase(Locale.ROOT);
        String lowerMime = mimeType == null ? "" : mimeType.toLowerCase(Locale.ROOT);
        for (String token : acceptTokens) {
            if ("*/*".equals(token) || "*".equals(token)) {
                return true;
            }
            if (token.startsWith(".")) {
                if (lowerName.endsWith(token)) {
                    return true;
                }
            } else if (token.endsWith("/*")) {
                String prefix = token.substring(0, token.length() - 1);
                if (lowerMime.startsWith(prefix)) {
                    return true;
                }
            } else if (token.contains("/")) {
                if (token.equals(lowerMime)) {
                    return true;
                }
            }
        }
        return false;
    }

    /** Deduplicates selected URIs while preserving selection order and skipping nulls. */
    static <T> List<T> deduplicate(List<T> items) {
        if (items == null || items.isEmpty()) {
            return Collections.emptyList();
        }
        LinkedHashSet<T> unique = new LinkedHashSet<>();
        for (T item : items) {
            if (item != null) {
                unique.add(item);
            }
        }
        return Collections.unmodifiableList(new ArrayList<>(unique));
    }

    /**
     * Breadth-first traversal of a SAF document tree with cycle, depth, and file-count bounds.
     * Collects leaf document IDs that match {@code acceptTokens}.
     */
    static TreeResult collectTreeEntries(String rootDocId, List<String> acceptTokens, TreeReader reader) {
        return collectTreeEntries(rootDocId, acceptTokens, reader, MAX_TREE_FILES, MAX_TREE_DEPTH);
    }

    static TreeResult collectTreeEntries(
            String rootDocId,
            List<String> acceptTokens,
            TreeReader reader,
            int maxFiles,
            int maxDepth) {
        if (rootDocId == null || rootDocId.isEmpty() || reader == null || maxFiles <= 0) {
            return new TreeResult(Collections.emptyList(), false);
        }
        List<String> collected = new ArrayList<>();
        Set<String> visitedDirs = new HashSet<>();
        Set<String> seenFiles = new HashSet<>();
        ArrayDeque<DirFrame> queue = new ArrayDeque<>();
        visitedDirs.add(rootDocId);
        queue.add(new DirFrame(rootDocId, 0));
        boolean truncated = false;

        while (!queue.isEmpty()) {
            DirFrame current = queue.poll();
            List<TreeNode> children = reader.listChildren(current.docId);
            if (children == null) continue;
            for (TreeNode child : children) {
                if (child == null || child.documentId == null || child.documentId.isEmpty()) continue;
                if (child.directory) {
                    if (current.depth < maxDepth && visitedDirs.add(child.documentId)) {
                        queue.add(new DirFrame(child.documentId, current.depth + 1));
                    }
                    continue;
                }
                if (!matchesAccept(child.displayName, child.mimeType, acceptTokens)) {
                    continue;
                }
                if (seenFiles.add(child.documentId)) {
                    if (collected.size() >= maxFiles) {
                        truncated = true;
                        return new TreeResult(collected, true);
                    }
                    collected.add(child.documentId);
                }
            }
        }
        return new TreeResult(collected, truncated);
    }

    private static final class DirFrame {
        final String docId;
        final int depth;

        DirFrame(String docId, int depth) {
            this.docId = docId;
            this.depth = depth;
        }
    }
}

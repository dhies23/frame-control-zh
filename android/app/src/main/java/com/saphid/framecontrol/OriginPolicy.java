package com.saphid.framecontrol;

import java.net.URI;
import java.util.Locale;

/**
 * Restricts WebView navigation, downloads, and bridge messages to the active
 * loopback SSH tunnel origin while routing safe external links to the system browser.
 */
final class OriginPolicy {
    enum Decision { STAY, LOCAL_BLOB, EXTERNAL, BLOCK }

    private final int localPort;

    OriginPolicy(int localPort) {
        this.localPort = localPort;
    }

    int localPort() {
        return localPort;
    }

    String origin() {
        if (localPort < 1 || localPort > 65535) {
            throw new IllegalStateException("No active tunnel port");
        }
        return "http://127.0.0.1:" + localPort;
    }

    boolean isBridgeOriginAllowed(boolean isMainFrame, String scheme, String host, int port) {
        return isMainFrame
                && localPort >= 1 && localPort <= 65535
                && scheme != null && "http".equalsIgnoreCase(scheme)
                && "127.0.0.1".equals(host)
                && port == localPort;
    }

    boolean isLocalTunnelUri(URI uri) {
        if (uri == null || localPort < 1 || localPort > 65535) return false;
        String scheme = uri.getScheme();
        String host = uri.getHost();
        if (scheme == null || host == null) return false;
        if (uri.getRawUserInfo() != null) return false;
        return "http".equalsIgnoreCase(scheme)
                && "127.0.0.1".equals(host)
                && uri.getPort() == localPort;
    }

    boolean isLocalBlobUrl(String rawUrl) {
        if (rawUrl == null || localPort < 1 || localPort > 65535) return false;
        String prefix = "blob:http://127.0.0.1:" + localPort + "/";
        return rawUrl.length() > prefix.length()
                && rawUrl.regionMatches(true, 0, prefix, 0, prefix.length())
                && rawUrl.indexOf('@', prefix.length()) < 0;
    }

    Decision decideNavigation(String rawUrl) {
        if (rawUrl == null) return Decision.BLOCK;
        String trimmed = rawUrl.trim();
        if (trimmed.isEmpty()) return Decision.BLOCK;
        if (isLocalBlobUrl(trimmed)) return Decision.LOCAL_BLOB;
        String lower = trimmed.toLowerCase(Locale.ROOT);
        if ("about:blank".equals(lower)) {
            return Decision.STAY;
        }
        return decideHttpUrl(trimmed);
    }

    Decision decideDownload(String rawUrl) {
        if (rawUrl == null) return Decision.BLOCK;
        String trimmed = rawUrl.trim();
        if (trimmed.isEmpty()) return Decision.BLOCK;
        if (isLocalBlobUrl(trimmed)) return Decision.LOCAL_BLOB;
        return decideHttpUrl(trimmed);
    }

    private Decision decideHttpUrl(String rawUrl) {
        URI uri;
        try {
            uri = URI.create(rawUrl);
        } catch (IllegalArgumentException e) {
            return Decision.BLOCK;
        }
        if (isLocalTunnelUri(uri)) {
            return Decision.STAY;
        }
        String scheme = uri.getScheme();
        String host = uri.getHost();
        if (scheme == null || host == null || host.isEmpty()) {
            return Decision.BLOCK;
        }
        String lowerScheme = scheme.toLowerCase(Locale.ROOT);
        if (!"http".equals(lowerScheme) && !"https".equals(lowerScheme)) {
            return Decision.BLOCK;
        }
        if (isLoopbackHost(host)) {
            return Decision.BLOCK;
        }
        return Decision.EXTERNAL;
    }

    static boolean isLoopbackHost(String host) {
        if (host == null) return false;
        String lower = host.toLowerCase(Locale.ROOT);
        if (lower.startsWith("[") && lower.endsWith("]")) {
            lower = lower.substring(1, lower.length() - 1);
        }
        return "localhost".equals(lower)
                || "127.0.0.1".equals(lower)
                || "::1".equals(lower)
                || "0:0:0:0:0:0:0:1".equals(lower)
                || lower.startsWith("127.");
    }
}

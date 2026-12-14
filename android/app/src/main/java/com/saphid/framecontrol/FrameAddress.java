package com.saphid.framecontrol;

import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/** Parses and formats Frame SSH addresses (host, host:port, [ipv6]:port, and user). */
final class FrameAddress {
    final String host;
    final int port;
    final String user;

    FrameAddress(String host, int port, String user) {
        this.host = host;
        this.port = port;
        this.user = user;
    }

    static FrameAddress parse(String rawHost, String rawUser) {
        if (rawHost == null || rawUser == null) return null;
        String input = rawHost.trim();
        String user = rawUser.trim();
        if (input.isEmpty() || user.isEmpty()) return null;
        if (containsUnsafeChars(input) || containsUnsafeChars(user)) return null;

        String host;
        int port = 22;
        if (input.startsWith("[")) {
            int close = input.indexOf(']');
            if (close <= 1) return null;
            host = input.substring(1, close);
            String rest = input.substring(close + 1);
            if (!rest.isEmpty()) {
                if (!rest.startsWith(":")) return null;
                port = parsePort(rest.substring(1));
                if (port < 1) return null;
            }
        } else {
            int firstColon = input.indexOf(':');
            int lastColon = input.lastIndexOf(':');
            if (firstColon > 0 && firstColon == lastColon) {
                host = input.substring(0, firstColon);
                port = parsePort(input.substring(firstColon + 1));
                if (port < 1) return null;
            } else {
                host = input;
            }
        }
        if (host.isEmpty() || host.startsWith("-") || user.startsWith("-")) return null;
        return new FrameAddress(host, port, user);
    }

    /** Host key lookup key: plain host on default port 22, or [host]:port otherwise. */
    String hostKeyId() {
        return port == 22 ? host : "[" + host + "]:" + port;
    }

    /** Address string shown back in Setup and Waiting views. */
    String displayAddress() {
        if (port == 22) return host;
        return host.contains(":") ? "[" + host + "]:" + port : host + ":" + port;
    }

    /** Builds an encoded authority suitable for ssh:// or sftp:// URIs. */
    String uriAuthority() {
        String encodedUser;
        try {
            encodedUser = URLEncoder.encode(user, StandardCharsets.UTF_8.name()).replace("+", "%20");
        } catch (Exception e) {
            encodedUser = user;
        }
        String formattedHost = host.contains(":") ? "[" + host + "]" : host;
        return encodedUser + "@" + formattedHost + (port == 22 ? "" : ":" + port);
    }

    private static int parsePort(String raw) {
        if (raw.isEmpty() || raw.length() > 5) return -1;
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if (c < '0' || c > '9') return -1;
        }
        int parsed = Integer.parseInt(raw);
        return (parsed >= 1 && parsed <= 65535) ? parsed : -1;
    }

    private static boolean containsUnsafeChars(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c <= 0x20 || c >= 0x7F || c == '/' || c == '\\' || c == '@' || c == '?' || c == '#') {
                return true;
            }
        }
        return false;
    }
}

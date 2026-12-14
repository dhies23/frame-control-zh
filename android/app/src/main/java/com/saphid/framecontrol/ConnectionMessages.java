package com.saphid.framecontrol;

import java.util.Locale;

/**
 * Android-specific setup, reconnect, error, and companion app copy.
 * Keeps iOS/desktop-only wording out of the Android companion experience.
 */
final class ConnectionMessages {
    static final String SETUP_TITLE = "Connect to your Steam Frame";
    static final String SETUP_SUBTITLE =
            "Keep your Steam Frame and this Android device on the same Wi-Fi network (or both on Tailscale). "
                    + "On the Frame, open Steam Settings → System → Enable Developer Mode, then Developer → Set User Password.";
    static final String SETUP_HOST_HINT = "Frame address (frame.local, IP, or Tailscale name)";
    static final String SETUP_KEY_NOTE =
            "On first connection, confirm the Frame's SSH fingerprint. Your Developer Mode password is used once "
                    + "to add this device's key and is never saved.";
    static final String WAITING_TITLE = "Waiting for your Frame";
    static final String WAITING_GUIDANCE =
            "Put the headset on, or press its power button, to wake it. Asleep, the Frame drops off Wi-Fi until woken.\n\n"
                    + "• Check that your Frame and this Android device are on the same Wi-Fi network, or both connected to Tailscale.\n"
                    + "• If frame.local doesn't resolve on Android, open Connection setup and enter the Frame's IP address or Tailscale name.";
    static final String WEB_RECONNECT_ERROR =
            "Lost the connection to the Frame. Wake the headset, check Wi-Fi or Tailscale, or tap Change headset to reconnect.";
    static final String WEB_CRASH_RECOVERY =
            "The Frame Control page stopped responding on Android. Tap Try again to reload it, or open Connection setup.";
    static final String NOTIFICATION_DENIED =
            "Notifications are off. Allow them in Android Settings → Apps → Frame Control, then try again.";

    static final class FailureInfo {
        final String headline;
        final String detail;
        final boolean needsPairing;

        FailureInfo(String headline, String detail, boolean needsPairing) {
            this.headline = headline;
            this.detail = detail;
            this.needsPairing = needsPairing;
        }
    }

    private ConnectionMessages() {}

    static FailureInfo describeFailure(Throwable error, String host) {
        String target = (host == null || host.trim().isEmpty()) ? "your Frame" : host.trim();
        String diagnostic = collectDiagnostics(error);
        String lower = diagnostic.toLowerCase(Locale.ROOT);

        if (lower.contains("hostkey has been changed") || lower.contains("host key has been changed")) {
            return new FailureInfo(
                    "Frame SSH identity changed",
                    "The SSH host key at " + target + " changed (after a reinstall or a different device at this address). "
                            + "Tap Forget this Frame in Connection setup, then pair again after confirming the new fingerprint.",
                    true);
        }
        if (lower.contains("reject hostkey") || lower.contains("hostkey") && lower.contains("not_included")) {
            return new FailureInfo(
                    "Fingerprint not confirmed",
                    "You didn't confirm the Frame's SSH fingerprint at " + target
                            + ". Try again and verify the fingerprint shown on the headset.",
                    false);
        }
        if (lower.contains("auth fail") || lower.contains("auth cancel") || lower.contains("userauth")) {
            return new FailureInfo(
                    "Pair with the Frame again",
                    "The Frame didn't accept the login. Check the Developer Mode password, "
                            + "or tap 'Or add this device's key yourself' to copy this device's SSH key.",
                    true);
        }
        if (lower.contains("econnrefused") || lower.contains("connection refused")) {
            return new FailureInfo(
                    "Can't reach SSH on the Frame",
                    "The Frame refused SSH on " + target
                            + ". Check that Developer Mode is still enabled in Steam Settings → System.",
                    false);
        }
        if (lower.contains("unknownhost") || lower.contains("eai_nodata")
                || lower.contains("unable to resolve host") || lower.contains("no address associated")) {
            String mdnsHint = target.toLowerCase(Locale.ROOT).endsWith(".local")
                    ? " Android mDNS doesn't always resolve .local names—try the Frame's IP address or Tailscale name."
                    : " Check the address, or try the Frame's IP address or Tailscale name.";
            return new FailureInfo(
                    "Can't find " + target,
                    "This Android device couldn't resolve " + target + " on the current network." + mdnsHint,
                    false);
        }
        if (lower.contains("timed out") || lower.contains("timeout")
                || lower.contains("enetunreach") || lower.contains("ehostunreach")
                || lower.contains("no route to host") || lower.contains("network is unreachable")
                || lower.contains("host is down") || lower.contains("socket is not connected")) {
            return new FailureInfo(
                    "Waiting for your Frame",
                    "Can't reach " + target + ". Make sure the Frame is awake, on the same Wi-Fi or Tailscale network "
                            + "as this Android device, and not blocked by a VPN or Private DNS.",
                    false);
        }
        String fallback = bestUserMessage(error);
        return new FailureInfo(
                "Can't connect to the Frame",
                "Couldn't connect to " + target + ": " + fallback,
                false);
    }

    static String openExternalMissingHint(String what) {
        if ("steamlink".equals(what)) {
            return "Install Steam Link from Google Play to open this.";
        }
        if ("rdp".equals(what)) {
            return "Install Windows App (Microsoft Remote Desktop) from Google Play to open this.";
        }
        if ("terminal".equals(what)) {
            return "Install an Android SSH app such as Termux or JuiceSSH to open SSH links.";
        }
        if ("sftp".equals(what)) {
            return "Install an Android SFTP app such as Material Files or Termius to open SFTP links.";
        }
        return "No Android app is installed to open " + what + ".";
    }

    private static String collectDiagnostics(Throwable error) {
        if (error == null) return "";
        StringBuilder sb = new StringBuilder();
        Throwable current = error;
        int depth = 0;
        while (current != null && depth < 6) {
            String name = current.getClass().getSimpleName();
            String msg = current.getMessage();
            if (!name.isEmpty()) {
                if (sb.length() > 0) sb.append(' ');
                sb.append(name);
            }
            if (msg != null && !msg.trim().isEmpty()) {
                if (sb.length() > 0) sb.append(": ");
                sb.append(msg.trim());
            }
            current = current.getCause();
            depth++;
        }
        return sb.toString();
    }

    private static String bestUserMessage(Throwable error) {
        Throwable current = error;
        int depth = 0;
        while (current != null && depth < 6) {
            String msg = current.getMessage();
            if (msg != null && !msg.trim().isEmpty()) {
                return msg.trim();
            }
            current = current.getCause();
            depth++;
        }
        return "Unknown connection error";
    }
}

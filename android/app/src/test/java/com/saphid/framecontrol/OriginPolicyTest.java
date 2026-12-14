package com.saphid.framecontrol;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.net.URI;

public final class OriginPolicyTest {
    @Test public void allowsOnlyActiveLoopbackTunnelOrigin() {
        OriginPolicy policy = new OriginPolicy(41234);

        assertEquals("http://127.0.0.1:41234", policy.origin());
        assertEquals(OriginPolicy.Decision.STAY, policy.decideNavigation("http://127.0.0.1:41234/?key=abc"));
        assertEquals(OriginPolicy.Decision.STAY, policy.decideNavigation("about:blank"));
        assertEquals(OriginPolicy.Decision.LOCAL_BLOB,
                policy.decideNavigation("blob:http://127.0.0.1:41234/11111111-2222-3333-4444-555555555555"));
        assertEquals(OriginPolicy.Decision.EXTERNAL, policy.decideNavigation("https://store.steampowered.com/app/1"));
        assertEquals(OriginPolicy.Decision.EXTERNAL, policy.decideNavigation("http://example.com/guide"));
    }

    @Test public void blocksWrongLoopbackPortsUserInfoAndUnsafeSchemes() {
        OriginPolicy policy = new OriginPolicy(41234);

        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("http://127.0.0.1:9999/"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("http://localhost:41234/"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("http://[::1]:41234/"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("http://user@127.0.0.1:41234/"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("https://127.0.0.1:41234/"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("file:///etc/hosts"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("javascript:alert(1)"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideNavigation("data:text/html,<script>alert(1)</script>"));
        assertEquals(OriginPolicy.Decision.BLOCK,
                policy.decideNavigation("blob:http://127.0.0.1:9999/11111111-2222-3333-4444-555555555555"));
        assertEquals(OriginPolicy.Decision.BLOCK,
                policy.decideNavigation("blob:https://evil.example/11111111-2222-3333-4444-555555555555"));
    }

    @Test public void enforcesDownloadAndBridgeOrigins() {
        OriginPolicy policy = new OriginPolicy(45678);

        assertEquals(OriginPolicy.Decision.STAY, policy.decideDownload("http://127.0.0.1:45678/api/power/report?id=1"));
        assertEquals(OriginPolicy.Decision.LOCAL_BLOB, policy.decideDownload("blob:http://127.0.0.1:45678/report-1"));
        assertEquals(OriginPolicy.Decision.EXTERNAL, policy.decideDownload("https://example.org/app.apk"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideDownload("http://127.0.0.1:12345/secret"));
        assertEquals(OriginPolicy.Decision.BLOCK, policy.decideDownload("content://com.example/provider/1"));

        assertTrue(policy.isBridgeOriginAllowed(true, "http", "127.0.0.1", 45678));
        assertFalse(policy.isBridgeOriginAllowed(false, "http", "127.0.0.1", 45678));
        assertFalse(policy.isBridgeOriginAllowed(true, "https", "127.0.0.1", 45678));
        assertFalse(policy.isBridgeOriginAllowed(true, "http", "localhost", 45678));
        assertFalse(policy.isBridgeOriginAllowed(true, "http", "127.0.0.1", 9999));

        assertTrue(policy.isLocalTunnelUri(URI.create("http://127.0.0.1:45678/api/files/log.txt")));
        assertFalse(policy.isLocalTunnelUri(URI.create("http://evil@127.0.0.1:45678/api/files/log.txt")));
        assertFalse(policy.isLocalTunnelUri(URI.create("https://example.com/redirect")));
    }
}

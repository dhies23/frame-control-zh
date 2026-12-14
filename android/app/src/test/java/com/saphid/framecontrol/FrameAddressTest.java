package com.saphid.framecontrol;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;

import org.junit.Test;

public final class FrameAddressTest {
    @Test public void parsesHostPortIpv6AndFormatsAuthority() {
        FrameAddress plain = FrameAddress.parse("frame.local", "steamos");
        assertNotNull(plain);
        assertEquals("frame.local", plain.host);
        assertEquals(22, plain.port);
        assertEquals("frame.local", plain.hostKeyId());
        assertEquals("steamos@frame.local", plain.uriAuthority());

        FrameAddress customPort = FrameAddress.parse("192.168.1.42:2222", "steamos");
        assertNotNull(customPort);
        assertEquals("192.168.1.42", customPort.host);
        assertEquals(2222, customPort.port);
        assertEquals("[192.168.1.42]:2222", customPort.hostKeyId());
        assertEquals("192.168.1.42:2222", customPort.displayAddress());
        assertEquals("steamos@192.168.1.42:2222", customPort.uriAuthority());

        FrameAddress ipv6 = FrameAddress.parse("[fd7a:115c:a1e0::1]:2200", "deck");
        assertNotNull(ipv6);
        assertEquals("fd7a:115c:a1e0::1", ipv6.host);
        assertEquals(2200, ipv6.port);
        assertEquals("deck@[fd7a:115c:a1e0::1]:2200", ipv6.uriAuthority());
    }

    @Test public void rejectsInvalidAddressesAndControlChars() {
        assertNull(FrameAddress.parse("", "steamos"));
        assertNull(FrameAddress.parse("frame.local", ""));
        assertNull(FrameAddress.parse("frame.local:0", "steamos"));
        assertNull(FrameAddress.parse("frame.local:70000", "steamos"));
        assertNull(FrameAddress.parse("frame.local:abc", "steamos"));
        assertNull(FrameAddress.parse("-oProxyCommand=bad", "steamos"));
        assertNull(FrameAddress.parse("frame.local/path", "steamos"));
        assertNull(FrameAddress.parse("frame.local", "user name"));
    }
}

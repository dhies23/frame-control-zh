package com.saphid.framecontrol;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public final class FilePickerPolicyTest {
    @Test public void normalizesCommaSeparatedAndMixedCaseAcceptTokens() {
        List<String> tokens = FilePickerPolicy.normalizeAcceptTokens(
                new String[]{".APK, .obb ", "  .XAPK,.apks", "", null, ".apk"});
        assertEquals(Arrays.asList(".apk", ".obb", ".xapk", ".apks"), tokens);
    }

    @Test public void fallsBackToAllFilesForCustomFrameExtensions() {
        assertEquals(0, FilePickerPolicy.resolveSafMimeTypes(
                FilePickerPolicy.normalizeAcceptTokens(new String[]{".apk,.obb,.xapk,.apks,.apkm"})).length);
        assertEquals(0, FilePickerPolicy.resolveSafMimeTypes(
                FilePickerPolicy.normalizeAcceptTokens(new String[]{".mp4,.png,.splat"})).length);
        assertEquals(0, FilePickerPolicy.resolveSafMimeTypes(
                FilePickerPolicy.normalizeAcceptTokens(new String[]{".apk,.zip,.exe"})).length);
        assertEquals(0, FilePickerPolicy.resolveSafMimeTypes(Collections.singletonList("*/*")).length);

        assertArrayEquals(
                new String[]{"image/png", "image/jpeg"},
                FilePickerPolicy.resolveSafMimeTypes(Arrays.asList(".png", ".jpg", ".jpeg")));
        assertArrayEquals(
                new String[]{"image/*", "video/mp4"},
                FilePickerPolicy.resolveSafMimeTypes(Arrays.asList("image/*", "video/mp4")));
    }

    @Test public void deduplicatesMultiSelectResultsPreservingOrder() {
        List<String> deduped = FilePickerPolicy.deduplicate(Arrays.asList("u1", null, "u2", "u1", "u3"));
        assertEquals(Arrays.asList("u1", "u2", "u3"), deduped);
    }

    @Test public void collectsNestedAndroidBackupFolderFilesWithFiltering() {
        Map<String, List<FilePickerPolicy.TreeNode>> tree = new HashMap<>();
        tree.put("root", Arrays.asList(
                new FilePickerPolicy.TreeNode("apk1", "base.apk", "application/vnd.android.package-archive", false, 1200),
                new FilePickerPolicy.TreeNode("readme", "README.txt", "text/plain", false, 50),
                new FilePickerPolicy.TreeNode("obbDir", "obb", "vnd.android.document/directory", true, -1)
        ));
        tree.put("obbDir", Arrays.asList(
                new FilePickerPolicy.TreeNode("obb1", "main.1.com.example.game.obb", "application/octet-stream", false, 4096),
                new FilePickerPolicy.TreeNode("obb2", "patch.1.com.example.game.obb", "application/octet-stream", false, 2048)
        ));

        List<String> backupAccept = FilePickerPolicy.normalizeAcceptTokens(new String[]{".apk,.obb,.xapk,.apks,.apkm"});
        FilePickerPolicy.TreeResult filtered = FilePickerPolicy.collectTreeEntries("root", backupAccept, tree::get);
        assertFalse(filtered.truncated);
        assertEquals(Arrays.asList("apk1", "obb1", "obb2"), filtered.documentIds);

        FilePickerPolicy.TreeResult all = FilePickerPolicy.collectTreeEntries("root", Collections.emptyList(), tree::get);
        assertFalse(all.truncated);
        assertEquals(Arrays.asList("apk1", "readme", "obb1", "obb2"), all.documentIds);
    }

    @Test public void guardsAgainstDirectoryCyclesDepthAndFileCaps() {
        Map<String, List<FilePickerPolicy.TreeNode>> cyclic = new HashMap<>();
        cyclic.put("root", Arrays.asList(
                new FilePickerPolicy.TreeNode("f1", "a.zip", "application/zip", false, 10),
                new FilePickerPolicy.TreeNode("sub", "sub", "vnd.android.document/directory", true, -1)
        ));
        cyclic.put("sub", Arrays.asList(
                new FilePickerPolicy.TreeNode("root", "loop", "vnd.android.document/directory", true, -1),
                new FilePickerPolicy.TreeNode("f2", "b.zip", "application/zip", false, 10),
                new FilePickerPolicy.TreeNode("f3", "c.zip", "application/zip", false, 10)
        ));

        FilePickerPolicy.TreeResult capped = FilePickerPolicy.collectTreeEntries(
                "root", Collections.emptyList(), cyclic::get, 2, 4);
        assertTrue(capped.truncated);
        assertEquals(Arrays.asList("f1", "f2"), capped.documentIds);

        FilePickerPolicy.TreeResult shallow = FilePickerPolicy.collectTreeEntries(
                "root", Collections.emptyList(), cyclic::get, 10, 0);
        assertFalse(shallow.truncated);
        assertEquals(Collections.singletonList("f1"), shallow.documentIds);
    }
}

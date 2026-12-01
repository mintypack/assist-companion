package io.github.mintypack.companion.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StageUrlsTest {
    @Test
    fun stageUrlUsesTheAppLayout() {
        assertEquals("http://10.0.0.5:8765/stage?client=app", stageUrl("http://10.0.0.5:8765"))
        assertEquals("http://10.0.0.5:8765/stage?client=app", stageUrl("http://10.0.0.5:8765/"))
    }

    @Test
    fun sameOriginIsAllowed() {
        assertTrue(isBackendOrigin("http://10.0.0.5:8765/stage?client=app", "http://10.0.0.5:8765"))
        assertTrue(isBackendOrigin("HTTP://NAS.lan/x", "http://nas.lan:80"))
    }

    @Test
    fun otherOriginsAreRefused() {
        assertFalse(isBackendOrigin("http://10.0.0.5:9000/", "http://10.0.0.5:8765"))
        assertFalse(isBackendOrigin("https://10.0.0.5:8765/", "http://10.0.0.5:8765"))
        assertFalse(isBackendOrigin("https://example.com/", "http://10.0.0.5:8765"))
        assertFalse(isBackendOrigin("javascript:alert(1)", "http://10.0.0.5:8765"))
    }
}

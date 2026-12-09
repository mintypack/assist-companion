package io.github.mintypack.companion.settings

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TabletSettingsTest {
    @Test
    fun defaultsMatchTheSpec() {
        val settings = TabletSettings()
        assertEquals("", settings.backendUrl)
        assertEquals("", settings.token)
        assertEquals(6, settings.followUpSeconds)
        assertEquals(15, settings.maxSpeechSeconds)
        assertEquals(1_000, settings.endSilenceMs)
        assertEquals(false, settings.listenWhileTalking)
        assertEquals(Sensitivity.NORMAL, settings.sensitivity)
        assertNull(settings.screenOffMinutes)
        assertEquals(false, settings.kiosk)
        assertEquals(true, settings.wakeChime)
    }

    @Test
    fun toStringRedactsTheToken() {
        val text = TabletSettings(backendUrl = "http://nas.lan:8765", token = "secret").toString()
        assertFalse(text.contains("secret"))
        assertTrue(text.contains("<redacted>"))
        assertTrue(text.contains("http://nas.lan:8765"))
    }

    @Test
    fun jsonRoundTrips() {
        val settings = TabletSettings(
            backendUrl = "http://nas.lan:8765",
            token = "secret",
            followUpSeconds = 10,
            maxSpeechSeconds = 40,
            endSilenceMs = 1_500,
            listenWhileTalking = true,
            sensitivity = Sensitivity.HIGH,
            screenOffMinutes = 30,
            kiosk = true,
            wakeChime = false,
            camera = false,
        )
        assertEquals(settings, TabletSettings.fromJson(settings.toJson()))
    }

    @Test
    fun cameraDefaultsToOn() {
        assertEquals(true, TabletSettings().camera)
        assertEquals(true, TabletSettings.fromJson("""{"kiosk":true}""").camera)
        assertEquals(false, TabletSettings.fromJson("""{"camera":false}""").camera)
    }

    @Test
    fun nullScreenOffRoundTrips() {
        val settings = TabletSettings(screenOffMinutes = null)
        assertEquals(settings, TabletSettings.fromJson(settings.toJson()))
    }

    @Test
    fun sensitivityIsLowercaseOnTheWire() {
        val json = JSONObject(TabletSettings(sensitivity = Sensitivity.LOW).toJson())
        assertEquals("low", json.getString("sensitivity"))
    }

    @Test
    fun outOfRangeFollowUpFallsBack() {
        val parsed = TabletSettings.fromJson("""{"followUpSeconds":99}""")
        assertEquals(6, parsed.followUpSeconds)
    }

    @Test
    fun outOfRangeFollowUpUsesGivenFallback() {
        val parsed = TabletSettings.fromJson(
            """{"followUpSeconds":-1}""",
            fallback = TabletSettings(followUpSeconds = 12),
        )
        assertEquals(12, parsed.followUpSeconds)
    }

    @Test
    fun outOfRangeListeningLimitsFallBack() {
        val parsed = TabletSettings.fromJson("""{"maxSpeechSeconds":51,"endSilenceMs":200}""")
        assertEquals(15, parsed.maxSpeechSeconds)
        assertEquals(1_000, parsed.endSilenceMs)
    }

    @Test
    fun listeningLimitsAtTheirBoundsAreKept() {
        val parsed = TabletSettings.fromJson("""{"maxSpeechSeconds":50,"endSilenceMs":300}""")
        assertEquals(50, parsed.maxSpeechSeconds)
        assertEquals(300, parsed.endSilenceMs)
    }

    @Test
    fun unknownSensitivityFallsBack() {
        val parsed = TabletSettings.fromJson("""{"sensitivity":"loud"}""")
        assertEquals(Sensitivity.NORMAL, parsed.sensitivity)
    }

    @Test
    fun outOfRangeScreenOffFallsBack() {
        val parsed = TabletSettings.fromJson("""{"screenOffMinutes":500}""")
        assertNull(parsed.screenOffMinutes)
    }

    @Test
    fun validFieldsSurviveInvalidOnes() {
        val parsed = TabletSettings.fromJson("""{"token":"abc","followUpSeconds":99,"kiosk":true}""")
        assertEquals("abc", parsed.token)
        assertEquals(6, parsed.followUpSeconds)
        assertEquals(true, parsed.kiosk)
    }

    @Test
    fun wakeChimeIsOnTheWire() {
        val json = JSONObject(TabletSettings(wakeChime = false).toJson())
        assertEquals(false, json.getBoolean("wakeChime"))
    }

    @Test
    fun missingOrInvalidWakeChimeUsesFallback() {
        assertEquals(true, TabletSettings.fromJson("""{"kiosk":true}""").wakeChime)
        val off = TabletSettings(wakeChime = false)
        assertEquals(false, TabletSettings.fromJson("""{"wakeChime":"no"}""", off).wakeChime)
        assertEquals(true, TabletSettings.fromJson("""{"wakeChime":true}""", off).wakeChime)
    }

    @Test
    fun malformedJsonReturnsFallback() {
        val fallback = TabletSettings(token = "keep")
        assertEquals(fallback, TabletSettings.fromJson("not json", fallback))
    }

    @Test
    fun wrongTypesFallBack() {
        val parsed = TabletSettings.fromJson("""{"token":5,"kiosk":"yes","followUpSeconds":"3","wakeChime":1}""")
        assertEquals(TabletSettings(), parsed)
    }

    @Test
    fun normalizeAddsSchemeAndKeepsPort() {
        assertEquals("http://10.0.0.5:8765", TabletSettings.normalizeBackendUrl("10.0.0.5:8765"))
    }

    @Test
    fun normalizeStripsPathAndTrailingSlash() {
        assertEquals(
            "http://nas.lan:8765",
            TabletSettings.normalizeBackendUrl("http://nas.lan:8765/stage/"),
        )
    }

    @Test
    fun normalizeKeepsHttps() {
        assertEquals("https://nas.lan", TabletSettings.normalizeBackendUrl(" https://nas.lan/ "))
    }

    @Test
    fun normalizeRejectsOtherSchemesAndEmpty() {
        assertNull(TabletSettings.normalizeBackendUrl("ftp://x"))
        assertNull(TabletSettings.normalizeBackendUrl(""))
    }

    @Test
    fun normalizeRejectsOutOfRangePorts() {
        assertNull(TabletSettings.normalizeBackendUrl("10.0.0.5:99999"))
        assertNull(TabletSettings.normalizeBackendUrl("http://nas.lan:0"))
        assertNull(TabletSettings.normalizeBackendUrl("http://nas.lan:65536"))
        assertEquals("http://nas.lan:65535", TabletSettings.normalizeBackendUrl("nas.lan:65535"))
        assertEquals("http://nas.lan:1", TabletSettings.normalizeBackendUrl("nas.lan:1"))
    }
}

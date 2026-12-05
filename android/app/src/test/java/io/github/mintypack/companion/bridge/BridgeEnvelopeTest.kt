package io.github.mintypack.companion.bridge

import io.github.mintypack.companion.service.LookRect
import io.github.mintypack.companion.settings.Sensitivity
import io.github.mintypack.companion.settings.TabletSettings
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BridgeEnvelopeTest {
    @Test
    fun parsesSend() {
        val parsed = BridgeEnvelope.parsePage("""{"kind":"send","message":{"type":"hello","n":1}}""")
        require(parsed is PageMessage.Send)
        val message = JSONObject(parsed.messageJson)
        assertEquals("hello", message.getString("type"))
        assertEquals(1, message.getInt("n"))
    }

    @Test
    fun parsesPlayback() {
        assertEquals(
            PageMessage.Playback(drained = false),
            BridgeEnvelope.parsePage("""{"kind":"playback","event":"started"}"""),
        )
        assertEquals(
            PageMessage.Playback(drained = true),
            BridgeEnvelope.parsePage("""{"kind":"playback","event":"drained"}"""),
        )
        assertNull(BridgeEnvelope.parsePage("""{"kind":"playback","event":"other"}"""))
    }

    @Test
    fun parsesDevice() {
        assertEquals(
            PageMessage.Device("kitchen"),
            BridgeEnvelope.parsePage("""{"kind":"device","name":"kitchen"}"""),
        )
    }

    @Test
    fun parsesSaveSettings() {
        val parsed = BridgeEnvelope.parsePage(
            """{"kind":"saveSettings","settings":{"token":"t","sensitivity":"low"}}""",
        )
        assertEquals(
            PageMessage.SaveSettings(TabletSettings(token = "t", sensitivity = Sensitivity.LOW)),
            parsed,
        )
    }

    @Test
    fun parsesReady() {
        assertEquals(PageMessage.Ready, BridgeEnvelope.parsePage("""{"kind":"ready"}"""))
    }

    @Test
    fun parsesWake() {
        assertEquals(PageMessage.Wake, BridgeEnvelope.parsePage("""{"kind":"wake"}"""))
    }

    @Test
    fun malformedInputIsNull() {
        assertNull(BridgeEnvelope.parsePage("{}"))
        assertNull(BridgeEnvelope.parsePage("[]"))
        assertNull(BridgeEnvelope.parsePage("not json"))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"bogus"}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"send"}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"device"}"""))
    }

    @Test
    fun serverEmbedsTheMessageAsAnObject() {
        val json = JSONObject(BridgeEnvelope.server("""{"type":"x"}"""))
        assertEquals("server", json.getString("kind"))
        assertEquals("x", json.getJSONObject("message").getString("type"))
    }

    @Test
    fun audioIsBase64() {
        val text = BridgeEnvelope.audio(byteArrayOf(1, 2, 3))
        assertTrue(text.contains("AQID"))
        assertEquals("audio", JSONObject(text).getString("kind"))
    }

    @Test
    fun statusCarriesTheValue() {
        val json = JSONObject(BridgeEnvelope.status("unauthorized"))
        assertEquals("status", json.getString("kind"))
        assertEquals("unauthorized", json.getString("status"))
    }

    @Test
    fun micLevelAndNull() {
        assertEquals(0.5, JSONObject(BridgeEnvelope.mic(0.5f)).getDouble("level"), 1e-6)
        assertTrue(JSONObject(BridgeEnvelope.mic(null)).isNull("level"))
    }

    @Test
    fun settingsEmbedsTheSettingsObject() {
        val json = JSONObject(BridgeEnvelope.settings(TabletSettings(token = "t")))
        assertEquals("settings", json.getString("kind"))
        assertEquals("t", json.getJSONObject("settings").getString("token"))
    }

    @Test
    fun settingsCarriesCameraPermission() {
        val json = JSONObject(BridgeEnvelope.settings(TabletSettings(), "denied"))
        assertEquals("denied", json.getJSONObject("settings").getString("cameraPermission"))
    }

    @Test
    fun cameraPermissionFromThePageIsIgnored() {
        val parsed = BridgeEnvelope.parsePage(
            """{"kind":"saveSettings","settings":{"camera":false,"cameraPermission":"granted"}}""",
        )
        assertEquals(PageMessage.SaveSettings(TabletSettings(camera = false)), parsed)
    }

    @Test
    fun parsesLookRect() {
        assertEquals(
            PageMessage.LookRect("l1", LookRect(10.0, 20.5, 680.0, 510.0)),
            BridgeEnvelope.parsePage("""{"kind":"look_rect","id":"l1","x":10,"y":20.5,"width":680,"height":510}"""),
        )
    }

    @Test
    fun lookRectNeedsEveryNumberAndAnId() {
        assertNull(BridgeEnvelope.parsePage("""{"kind":"look_rect","id":"l1","x":10,"y":20,"width":680}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"look_rect","id":"l1","x":"a","y":20,"width":680,"height":5}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"look_rect","id":" ","x":1,"y":2,"width":3,"height":4}"""))
    }

    @Test
    fun parsesLookSwitchAndCancel() {
        assertEquals(PageMessage.LookSwitch("l1"), BridgeEnvelope.parsePage("""{"kind":"look_switch","id":"l1"}"""))
        assertEquals(PageMessage.LookCancel("l1"), BridgeEnvelope.parsePage("""{"kind":"look_cancel","id":"l1"}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"look_switch"}"""))
        assertNull(BridgeEnvelope.parsePage("""{"kind":"look_cancel","id":""}"""))
    }

    @Test
    fun lookStateCarriesCameraCountdownAndSwitchWindow() {
        val json = JSONObject(BridgeEnvelope.lookState("l1", "front", 3, 22_000))
        assertEquals("look_state", json.getString("kind"))
        assertEquals("l1", json.getString("id"))
        assertEquals("front", json.getString("camera"))
        assertEquals(3, json.getInt("countdown_s"))
        assertEquals(22_000L, json.getLong("switch_ms"))
    }

    @Test
    fun lookCapturedAndEnd() {
        assertEquals("""{"kind":"look_captured","id":"l1"}""", BridgeEnvelope.lookCaptured("l1"))
        assertEquals("""{"kind":"look_end","id":"l1"}""", BridgeEnvelope.lookEnd("l1"))
    }
}

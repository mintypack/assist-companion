package io.github.mintypack.companion.service

import io.github.mintypack.companion.settings.TabletSettings
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LookLogicTest {
    @Test
    fun parsesLookWithCameraAndTimeout() {
        assertEquals(
            LookRequest("l1", 3, "back", 30),
            parseLook("""{"type":"look","id":"l1","countdown_s":3,"camera":"back","timeout_s":30}"""),
        )
    }

    @Test
    fun parseLookDefaults() {
        assertEquals(
            LookRequest("l1", 3, "front", 15),
            parseLook("""{"type":"look","id":"l1","countdown_s":3,"camera":"side"}"""),
        )
        assertEquals(
            LookRequest("l1", 3, "front", 1),
            parseLook("""{"type":"look","id":"l1","countdown_s":3,"timeout_s":0}"""),
        )
    }

    @Test
    fun otherCameraFlips() {
        assertEquals("back", otherCamera("front"))
        assertEquals("front", otherCamera("back"))
    }

    @Test
    fun fallsBackToTheOtherCamera() {
        assertEquals("front", startCamera("back", hasFront = true, hasBack = false))
        assertEquals("back", startCamera("back", hasFront = true, hasBack = true))
        assertEquals("back", startCamera("front", hasFront = false, hasBack = true))
        assertNull(startCamera("front", hasFront = false, hasBack = false))
    }

    @Test
    fun switchWindowNeverNegative() {
        assertEquals(22_000L, switchWindowMs(nowMs = 0, deadlineMs = 30_000, countdownS = 3))
        assertEquals(0L, switchWindowMs(nowMs = 25_000, deadlineMs = 30_000, countdownS = 3))
        assertEquals(0L, switchWindowMs(nowMs = 40_000, deadlineMs = 30_000, countdownS = 3))
    }

    @Test
    fun parseLookRejectsBadInput() {
        assertNull(parseLook("""{"type":"look_cancel","id":"l1"}"""))
        assertNull(parseLook("""{"type":"look","id":"  ","countdown_s":3}"""))
        assertNull(parseLook("""{"type":"look","countdown_s":3}"""))
        assertNull(parseLook("not json"))
    }

    @Test
    fun parsesLookCancel() {
        assertEquals("l1", parseLookCancel("""{"type":"look_cancel","id":"l1"}"""))
    }

    @Test
    fun parseLookCancelRejectsBadInput() {
        assertNull(parseLookCancel("""{"type":"look","id":"l1"}"""))
        assertNull(parseLookCancel("""{"type":"look_cancel","id":""}"""))
        assertNull(parseLookCancel("{"))
    }

    @Test
    fun resultCarriesPhotosAndOmitsEmptyErrors() {
        val json = JSONObject(lookResultJson("l1", listOf(Photo("back", byteArrayOf(1, 2, 3))), emptyList()))
        assertEquals("look_result", json.getString("type"))
        assertEquals("l1", json.getString("id"))
        val photo = json.getJSONArray("photos").getJSONObject(0)
        assertEquals("back", photo.getString("camera"))
        assertEquals("AQID", photo.getString("jpeg"))
        assertFalse(json.has("errors"))
    }

    @Test
    fun resultKeepsGivenErrors() {
        val json = JSONObject(lookResultJson("l1", emptyList(), listOf("front" to "no camera")))
        val error = json.getJSONArray("errors").getJSONObject(0)
        assertEquals("front", error.getString("camera"))
        assertEquals("no camera", error.getString("message"))
        assertEquals(0, json.getJSONArray("photos").length())
    }

    @Test
    fun resultDropsOversizedPhotoWithError() {
        val big = Photo("front", ByteArray(2_000_001))
        val limit = Photo("back", ByteArray(2_000_000))
        val json = JSONObject(lookResultJson("l1", listOf(big, limit), emptyList()))
        val photos = json.getJSONArray("photos")
        assertEquals(1, photos.length())
        assertEquals("back", photos.getJSONObject(0).getString("camera"))
        val error = json.getJSONArray("errors").getJSONObject(0)
        assertEquals("front", error.getString("camera"))
        assertEquals("photo too large", error.getString("message"))
    }

    @Test
    fun cameraNeedsSettingAndPermission() {
        assertTrue(cameraAllowed(TabletSettings(camera = true), true))
        assertFalse(cameraAllowed(TabletSettings(camera = true), false))
        assertFalse(cameraAllowed(TabletSettings(camera = false), true))
    }

    @Test
    fun countdownIsClampedToTenSeconds() {
        assertEquals(0, clampCountdown(-2))
        assertEquals(3, clampCountdown(3))
        assertEquals(10, clampCountdown(10))
        assertEquals(10, clampCountdown(600))
    }

    @Test
    fun permissionStateTellsNeverAskedFromDenied() {
        assertEquals("granted", cameraPermissionState(granted = true, asked = false))
        assertEquals("granted", cameraPermissionState(granted = true, asked = true))
        assertEquals("denied", cameraPermissionState(granted = false, asked = true))
        assertEquals("unasked", cameraPermissionState(granted = false, asked = false))
    }

    @Test
    fun photoSizeFitsLongestSide() {
        assertEquals(1024 to 768, fitLongestSide(4000, 3000, 1024))
        assertEquals(576 to 1024, fitLongestSide(1080, 1920, 1024))
        assertEquals(1024 to 1024, fitLongestSide(2048, 2048, 1024))
    }

    @Test
    fun boxAspectIsPortraitWhenTheScreenIsNotWider() {
        assertEquals(3 to 4, boxAspect(1200, 1920))
        assertEquals(3 to 4, boxAspect(1000, 1000))
        assertEquals(4 to 3, boxAspect(1920, 1200))
    }

    @Test
    fun photoCropAppliesTheViewPortCropToAFullFrame() {
        assertEquals(PhotoCrop(0, 120, 1280, 720), photoCrop(1280, 960, 1280, 960, 0, 120, 1280, 840))
    }

    @Test
    fun photoCropSkipsAFullFrameCropAndAnAlreadyCroppedBitmap() {
        assertNull(photoCrop(1280, 960, 1280, 960, 0, 0, 1280, 960))
        assertNull(photoCrop(1280, 720, 1280, 960, 0, 120, 1280, 840))
    }

    @Test
    fun photoCropStaysInsideTheBitmap() {
        assertEquals(PhotoCrop(0, 0, 1280, 900), photoCrop(1280, 960, 1280, 960, -5, -10, 1300, 900))
    }

    @Test
    fun smallPhotoKeepsItsSize() {
        assertEquals(640 to 480, fitLongestSide(640, 480, 1024))
        assertEquals(1024 to 10, fitLongestSide(1024, 10, 1024))
    }

    @Test
    fun thinPhotoKeepsAtLeastOnePixel() {
        assertEquals(1024 to 1, fitLongestSide(10_000, 2, 1024))
    }

    @Test
    fun failedLookHasOneErrorForTheCamera() {
        assertEquals(listOf("back" to "camera is off"), failedLook("back", "camera is off"))
    }

    @Test
    fun ownerCancelIsAnError() {
        val json = JSONObject(lookResultJson("l1", emptyList(), failedLook("front", CANCELLED_BY_OWNER)))
        val error = json.getJSONArray("errors").getJSONObject(0)
        assertEquals("cancelled by the owner", error.getString("message"))
    }
}

package io.github.mintypack.companion.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class SetupStepsTest {
    private val checked = SetupProgress(addressChecked = true)

    @Test
    fun nothingHappensBeforeTheAddressIsChecked() {
        assertEquals(SetupStep.CHECK_ADDRESS, nextSetupStep(SetupProgress(), micGranted = true, overlayGranted = true))
    }

    @Test
    fun micIsAskedOnceThenExplained() {
        assertEquals(SetupStep.ASK_MIC, nextSetupStep(checked, micGranted = false, overlayGranted = false))
        val asked = checked.copy(micAsked = true)
        assertEquals(SetupStep.MIC_DENIED, nextSetupStep(asked, micGranted = false, overlayGranted = false))
    }

    @Test
    fun overlayScreenOpensAfterTheMic() {
        val micDone = checked.copy(micAsked = true)
        assertEquals(SetupStep.ASK_OVERLAY, nextSetupStep(micDone, micGranted = true, overlayGranted = false))
    }

    @Test
    fun anOpenOverlayScreenIsWaitedFor() {
        // The device bug: the permission dialog's resume came right after the overlay screen opened
        val opened = checked.copy(micAsked = true, overlayAsked = true)
        assertEquals(SetupStep.WAIT_OVERLAY, nextSetupStep(opened, micGranted = true, overlayGranted = false))
    }

    @Test
    fun comingBackWithoutTheOverlayOffersAChoice() {
        val returned = checked.copy(micAsked = true, overlayAsked = true, overlayReturned = true)
        assertEquals(SetupStep.OVERLAY_DENIED, nextSetupStep(returned, micGranted = true, overlayGranted = false))
        val skipped = returned.copy(overlaySkipped = true)
        assertEquals(SetupStep.OPEN_STAGE, nextSetupStep(skipped, micGranted = true, overlayGranted = false))
    }

    @Test
    fun stageOpensOnceEverythingIsGranted() {
        val returned = checked.copy(micAsked = true, overlayAsked = true, overlayReturned = true)
        assertEquals(SetupStep.OPEN_STAGE, nextSetupStep(returned, micGranted = true, overlayGranted = true))
        // Permissions granted earlier skip their steps
        assertEquals(SetupStep.OPEN_STAGE, nextSetupStep(checked, micGranted = true, overlayGranted = true))
    }
}

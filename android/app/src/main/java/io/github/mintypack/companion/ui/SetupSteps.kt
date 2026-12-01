package io.github.mintypack.companion.ui

/** What the setup screen does next. */
enum class SetupStep {
    CHECK_ADDRESS, // wait for a checked backend address
    ASK_MIC, // show the runtime permission dialog
    MIC_DENIED, // explain and offer the app settings
    ASK_OVERLAY, // open the "Display over other apps" settings screen
    WAIT_OVERLAY, // that screen was opened and the owner has not come back from it yet
    OVERLAY_DENIED, // back without granting: offer the screen again or continuing without it
    OPEN_STAGE,
}

/** Where setup stands; saved across activity recreation. */
data class SetupProgress(
    val addressChecked: Boolean = false,
    val micAsked: Boolean = false,
    val overlayAsked: Boolean = false,
    val overlayReturned: Boolean = false, // the owner left the overlay screen and came back
    val overlaySkipped: Boolean = false, // "Continue without it"
)

fun nextSetupStep(progress: SetupProgress, micGranted: Boolean, overlayGranted: Boolean): SetupStep = when {
    !progress.addressChecked -> SetupStep.CHECK_ADDRESS
    !micGranted -> if (progress.micAsked) SetupStep.MIC_DENIED else SetupStep.ASK_MIC
    overlayGranted || progress.overlaySkipped -> SetupStep.OPEN_STAGE
    !progress.overlayAsked -> SetupStep.ASK_OVERLAY
    !progress.overlayReturned -> SetupStep.WAIT_OVERLAY
    else -> SetupStep.OVERLAY_DENIED
}

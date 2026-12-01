package io.github.mintypack.companion.ui

import android.media.AudioManager
import android.view.KeyEvent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class VolumeKeysTest {
    @Test
    fun volumeKeysRaiseAndLowerMediaVolume() {
        assertEquals(AudioManager.ADJUST_RAISE, mediaVolumeDirection(KeyEvent.KEYCODE_VOLUME_UP))
        assertEquals(AudioManager.ADJUST_LOWER, mediaVolumeDirection(KeyEvent.KEYCODE_VOLUME_DOWN))
    }

    @Test
    fun otherKeysAreLeftToTheSystem() {
        assertNull(mediaVolumeDirection(KeyEvent.KEYCODE_VOLUME_MUTE))
        assertNull(mediaVolumeDirection(KeyEvent.KEYCODE_BACK))
    }
}

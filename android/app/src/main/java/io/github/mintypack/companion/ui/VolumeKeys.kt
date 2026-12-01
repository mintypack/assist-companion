package io.github.mintypack.companion.ui

import android.media.AudioManager
import android.view.KeyEvent

/**
 * The media volume adjustment for a volume key, or null for any other key. The stage sends
 * volume keys to media volume because the call audio mode used while listening during a reply
 * would otherwise make them change the call volume, which the voice does not use.
 */
fun mediaVolumeDirection(keyCode: Int): Int? =
    when (keyCode) {
        KeyEvent.KEYCODE_VOLUME_UP -> AudioManager.ADJUST_RAISE
        KeyEvent.KEYCODE_VOLUME_DOWN -> AudioManager.ADJUST_LOWER
        else -> null
    }

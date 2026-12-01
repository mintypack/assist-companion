package io.github.mintypack.companion.bridge

import android.webkit.JavascriptInterface

/**
 * The object the stage page sees as window.CompanionApp. The page calls post(json) with an
 * envelope; WebView calls it on its own background thread, so [onMessage] must be thread safe.
 */
class PageBridge(private val onMessage: (String) -> Unit) {
    @JavascriptInterface
    fun post(json: String) {
        onMessage(json)
    }
}

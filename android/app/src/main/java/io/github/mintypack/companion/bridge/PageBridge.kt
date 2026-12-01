package io.github.mintypack.companion.bridge

import android.webkit.JavascriptInterface

/**
 * The object the stage page sees as window.CompanionApp. The page calls post(json) with an
 * envelope; WebView calls it on its own background thread, so both callbacks must be thread safe.
 * Messages are dropped unless [isAllowed] says the WebView shows the backend's own page.
 */
class PageBridge(
    private val isAllowed: () -> Boolean,
    private val onMessage: (String) -> Unit,
) {
    @JavascriptInterface
    fun post(json: String) {
        if (isAllowed()) onMessage(json)
    }
}

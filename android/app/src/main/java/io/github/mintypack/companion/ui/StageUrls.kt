package io.github.mintypack.companion.ui

import java.net.URI
import java.net.URISyntaxException

/** The stage page in the app layout. */
fun stageUrl(backendUrl: String): String = backendUrl.trimEnd('/') + "/stage?client=app"

/** True when [url] has the backend's scheme, host and port, the only origin the stage WebView may show. */
fun isBackendOrigin(url: String, backendUrl: String): Boolean {
    val target = parse(url) ?: return false
    val backend = parse(backendUrl) ?: return false
    return target.scheme.equals(backend.scheme, ignoreCase = true) &&
        target.host.equals(backend.host, ignoreCase = true) &&
        effectivePort(target) == effectivePort(backend)
}

private fun parse(url: String): URI? =
    try {
        URI(url).takeIf { it.scheme != null && it.host != null }
    } catch (e: URISyntaxException) {
        null
    }

private fun effectivePort(uri: URI): Int = when {
    uri.port != -1 -> uri.port
    uri.scheme.equals("https", ignoreCase = true) -> 443
    else -> 80
}

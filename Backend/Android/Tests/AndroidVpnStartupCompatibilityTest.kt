// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune

fun main() {
    var checked = 0
    // API-availability and profile-name cases, without Android or networking.
    for (api in 24..36) {
        for (protocol in listOf("ToTS", "tots", "TOTS", "Soar", "CSQTT 2.1.9", "Jorey", "")) {
            val result = AndroidVpnStartupCompatibility.refusal(api, protocol)
            val mustRefuse = api < 30 && protocol.equals("ToTS", ignoreCase = true)
            check((result != null) == mustRefuse)
            if (mustRefuse) {
                check(result == AndroidVpnStartupCompatibility.UNSUPPORTED_TOTS)
                check(result.contains("Подключение не запущено"))
            }
            checked++
        }
    }

    // Rejecting a request must not overwrite live or in-progress status.
    for (connected in listOf(false, true)) {
        for (serviceConnected in listOf(false, true)) {
            for (id in listOf(0L, 7L)) {
                for (state in listOf("connected", "connecting", "checking", "disconnecting",
                    "disconnected", "error", "unknown")) {
                    val mayPublish = AndroidVpnStartupCompatibility.canPublishRefusal(
                        connected, state, serviceConnected, id,
                    )
                    check(mayPublish == (!connected && !serviceConnected && id == 0L &&
                        (state == "disconnected" || state == "error")))
                    checked++
                }
            }
        }
    }
    println("Android compatibility refusal: $checked passed")
}

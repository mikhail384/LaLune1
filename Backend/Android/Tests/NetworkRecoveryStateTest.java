// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

public final class NetworkRecoveryStateTest {
    private static int checks;
    private static void check(boolean value, String label) {
        checks++;
        if (!value) throw new AssertionError(label);
    }
    private static void is(NetworkRecoveryState s, long rx,
                           NetworkRecoveryState.Phase expected, String label) {
        check(s.phase(rx) == expected, label);
    }
    public static void main(String[] args) {
        final NetworkRecoveryState s = new NetworkRecoveryState();
        is(s, 0, NetworkRecoveryState.Phase.UNKNOWN, "initial unknown");
        check(s.available("cell", 0), "initial cell callback");
        check(!s.noInitialNetwork(0), "initial snapshot cannot replace pending callback");
        check(s.capabilities("cell", true, true, 0), "cell valid");
        is(s, 0, NetworkRecoveryState.Phase.READY, "initial default");
        check(!s.capabilities("cell", true, true, 0), "duplicate callback");
        check(s.available("wifi", 100), "cell to Wifi");
        is(s, 100, NetworkRecoveryState.Phase.WAITING, "switch waits for capabilities");
        check(!s.lost("cell", 100), "old cell onLost ignored");
        check(!s.capabilities("cell", true, true, 101), "old cell capabilities ignored");
        check(s.capabilities("wifi", true, true, 102), "wifi ready");
        is(s, 102, NetworkRecoveryState.Phase.RECOVERING, "no stale RX proof");
        is(s, 103, NetworkRecoveryState.Phase.READY, "fresh RX proves recovery");
        check(s.lost("wifi", 110), "internet lost");
        is(s, 200, NetworkRecoveryState.Phase.WAITING, "RX while lost cannot recover");
        check(s.available("cell2", 200), "wifi to mobile");
        check(s.capabilities("cell2", true, true, 200), "cell capabilities");
        is(s, 200, NetworkRecoveryState.Phase.RECOVERING, "wait for new RX");
        is(s, 201, NetworkRecoveryState.Phase.READY, "cell RX");
        check(s.capabilities("cell2", true, false, 201), "link loses usable capability");
        is(s, 201, NetworkRecoveryState.Phase.WAITING, "wait during outage");
        check(s.capabilities("cell2", true, true, 205), "link comes back");
        is(s, 205, NetworkRecoveryState.Phase.RECOVERING, "reset RX baseline");
        is(s, 206, NetworkRecoveryState.Phase.READY, "same network recovery");
        s.reset();
        check(s.noInitialNetwork(0), "manual start while offline");
        check(s.available("new", 0), "available after offline");
        check(s.capabilities("new", true, true, 1), "new network ready");
        is(s, 1, NetworkRecoveryState.Phase.RECOVERING, "first start after loss");
        is(s, 2, NetworkRecoveryState.Phase.READY, "first incoming packet");
        check(!s.noInitialNetwork(2), "late initial snapshot ignored");
        check(s.available("vpn", 2), "default changes to app-visible VPN");
        check(s.capabilities("vpn", false, false, 2), "VPN default ignored");
        is(s, 2, NetworkRecoveryState.Phase.UNKNOWN, "never claim VPN is offline");
        check(!s.lost("vpn", 2), "unknown physical network not a confirmed loss");
        s.reset();
        check(!s.lost("new", 0), "late callback after reset");
        is(s, 0, NetworkRecoveryState.Phase.UNKNOWN, "stop clears state");
        virtualDefaultAfterConfirmedOutage();
        virtualDefaultDuringVerification();
        System.out.println("PASS: " + checks + " network recovery checks");
    }

    private static void virtualDefaultAfterConfirmedOutage() {
        NetworkRecoveryState s = new NetworkRecoveryState();
        s.available("cell", 7);
        s.capabilities("cell", true, true, 7);
        s.lost("cell", 7);
        s.available("vpn", 7);
        s.capabilities("vpn", false, true, 8);
        is(s, 9, NetworkRecoveryState.Phase.WAITING, "VPN obscures physical link; retain prior outage");
        check(!s.lost("vpn", 9), "VPN disappearing is not a new physical outage");
        is(s, 10, NetworkRecoveryState.Phase.WAITING, "hidden interval cannot prove recovery");
        s.available("wifi", 10);
        s.capabilities("wifi", true, true, 12);
        is(s, 12, NetworkRecoveryState.Phase.RECOVERING, "exclude RX that preceded confirmation");
        check(!s.capabilities("wifi", true, true, 12), "duplicate callback remains idempotent");
        is(s, 11, NetworkRecoveryState.Phase.RECOVERING, "older counter cannot prove recovery");
        is(s, 13, NetworkRecoveryState.Phase.READY, "new RX after physical return");
        s.available("vpn2", 13); s.capabilities("vpn2", false, true, 13);
        is(s, 13, NetworkRecoveryState.Phase.UNKNOWN, "once verified, virtual default alone isn't an outage");
    }

    private static void virtualDefaultDuringVerification() {
        NetworkRecoveryState s = new NetworkRecoveryState();
        s.noInitialNetwork(0);
        s.available("wifi", 0); s.capabilities("wifi", true, true, 0);
        is(s, 0, NetworkRecoveryState.Phase.RECOVERING, "first physical link still unverified");
        s.available("v1", 0); s.capabilities("v1", false, false, 0);
        s.available("v2", 0); s.capabilities("v2", false, true, 1);
        is(s, 2, NetworkRecoveryState.Phase.WAITING, "multiple virtual defaults don't erase evidence");
        check(!s.lost("v1", 2), "ignore staggered stale loss");
        s.available("cell", 3); s.capabilities("cell", true, false, 3);
        is(s, 3, NetworkRecoveryState.Phase.WAITING, "unusable is not ready");
        s.capabilities("cell", true, true, 4);
        is(s, 4, NetworkRecoveryState.Phase.RECOVERING, "usable again still needs post-event RX");
        s.reset();
        is(s, 100, NetworkRecoveryState.Phase.UNKNOWN, "stop clears evidence and cannot resurrect");
        s.available("new", 0); s.capabilities("new", true, true, 0);
        is(s, 0, NetworkRecoveryState.Phase.READY, "explicit fresh session keeps release startup semantics");
    }
}

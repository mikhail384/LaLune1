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
        System.out.println("PASS: " + checks + " network recovery checks");
    }
}

// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import static com.lalune.lalune.PhysicalNetworkObservation.State.*;

public final class PhysicalNetworkObservationTest {
    private static int checks;
    private static void is(PhysicalNetworkObservation.State actual,
                           PhysicalNetworkObservation.State expected, String description) {
        checks++;
        if (actual != expected) throw new AssertionError(description + ": " + actual);
    }

    public static void main(String[] args) {
        PhysicalNetworkObservation s = new PhysicalNetworkObservation();
        is(s.state(), UNKNOWN, "empty registration is not evidence");
        is(s.capabilities("stale", true), UNKNOWN, "no matching onAvailable");
        is(s.available("wifi"), UNKNOWN, "available before capabilities");
        is(s.capabilities("wifi", true), PRESENT, "physical Wi-Fi");
        is(s.available("cell"), PRESENT, "overlap");
        is(s.capabilities("cell", true), PRESENT, "both transports");
        is(s.lost("wifi"), PRESENT, "cell survives losing Wi-Fi");
        is(s.capabilities("wifi", true), PRESENT, "stale capabilities ignored");
        is(s.lost("cell"), ABSENT, "last physical transport lost");
        is(s.lost("cell"), ABSENT, "duplicate loss");
        is(s.available("wifi2"), UNKNOWN, "return awaits evidence");
        is(s.capabilities("wifi2", false), ABSENT, "ineligible network");
        is(s.capabilities("wifi2", true), PRESENT, "physical transport present");
        is(s.available("wifi2"), PRESENT, "duplicate available retains evidence");
        is(s.capabilities("wifi2", false), ABSENT, "capability lost");
        is(s.capabilities("wifi2", true), PRESENT, "capability returned");
        is(s.available("cell2"), PRESENT, "pending handoff");
        is(s.lost("wifi2"), UNKNOWN, "do not infer loss before cell caps");
        is(s.capabilities("cell2", true), PRESENT, "handoff completes");
        is(s.lost("cell2"), ABSENT, "both gone");
        is(new PhysicalNetworkObservation().state(), UNKNOWN, "new registration has no stale evidence");
        System.out.println("PASS: " + checks + " physical observation checks");
    }
}


// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import java.io.*;
import java.nio.*;
import java.nio.channels.Pipe;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;

public final class LocalOwnershipTest {
    static int checks;
    static void yes(boolean yes) { if (!yes) throw new AssertionError("case " + checks); checks++; }
    static void await(CountDownLatch latch) {
        try { if(!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("timeout"); }
        catch(InterruptedException e) { throw new AssertionError(e); }
    }
    static final class PipePair implements Closeable {
        final Pipe pipe=Pipe.open();
        PipePair() throws IOException { pipe.source().configureBlocking(false); pipe.sink().configureBlocking(false); }
        public void close() throws IOException { pipe.source().close();pipe.sink().close();}
    }
    static void guardRaces() throws Exception {
        var pool=Executors.newFixedThreadPool(2);
        try {
            for (int i=0;i<30;i++) {
                var g=new LocalGuardLease<Pipe.SourceChannel>();
                yes(!g.ensure(()->true,()->null) && !g.isHeld());
                try (var stale=new PipePair();var active=new PipePair()) {
                    var entered=new CountDownLatch(1);
                    var go=new CountDownLatch(1);
                    var enabled=new AtomicBoolean(true);
                    var first=pool.submit(()->g.ensure(enabled::get,()->{
                        entered.countDown(); await(go); return stale.pipe.source();
                    }));
                    await(entered);
                    // Alternate the direct Stop and late Revoke/policy-disable paths.
                    if(i%2==0) g.clear(); else {enabled.set(false);g.cancelPending();}
                    yes(!g.isHeld());go.countDown();yes(!first.get(5,TimeUnit.SECONDS));
                    yes(!stale.pipe.source().isOpen());
                    enabled.set(true);
                    var made=new AtomicInteger();
                    LocalGuardLease.Factory<Pipe.SourceChannel> create=()->{made.incrementAndGet();return active.pipe.source();};
                    var a=pool.submit(()->g.ensure(enabled::get,create));
                    var b=pool.submit(()->g.ensure(enabled::get,create));
                    yes(a.get(5,TimeUnit.SECONDS)&&b.get(5,TimeUnit.SECONDS)&&made.get()==1);
                    g.cancelPending();yes(g.isHeld() && active.pipe.source().isOpen());
                    g.clear();g.clear();yes(!g.isHeld() && !active.pipe.source().isOpen());
                }
            }
        } finally {pool.shutdownNow();}
    }

    static void endpointTransfers() throws Exception {
        try(var retainedTun=new PipePair();var independentGuard=new PipePair();
            var old=new PipePair();var fresh=new PipePair();var late=new PipePair();var late2=new PipePair();
            var newSession=new PipePair();var cancelled=new PipePair()) {
            var slot=new LocalEndpointSlot<Pipe.SinkChannel>();
            var owner=slot.open(old.pipe.sink());
            yes(slot.use(owner, fd->fd.write(ByteBuffer.wrap(new byte[]{1}))));
            var sample=ByteBuffer.allocate(1);yes(old.pipe.source().read(sample)==1 && sample.array()[0]==1);
            var first=slot.reserve(owner,1);
            yes(first!=null && slot.reserve(owner,1)==null);
            slot.cancel(first);yes(!slot.adopt(first,cancelled.pipe.sink()) && !cancelled.pipe.sink().isOpen());
            yes(old.pipe.sink().isOpen());
            var second=slot.reserve(owner,2);
            var third=slot.reserve(owner,3);
            yes(!slot.adopt(second,late.pipe.sink()) && !late.pipe.sink().isOpen());
            yes(slot.adopt(third,fresh.pipe.sink()) && !old.pipe.sink().isOpen());
            yes(slot.use(owner, fd->fd.write(ByteBuffer.wrap(new byte[]{2}))));
            sample.clear();yes(fresh.pipe.source().read(sample)==1 && sample.array()[0]==2);
            var stopPending=slot.reserve(owner,4);
            slot.stop(owner);yes(!fresh.pipe.sink().isOpen());
            var nextOwner=slot.open(newSession.pipe.sink());
            yes(!slot.adopt(stopPending,late2.pipe.sink()) && !late2.pipe.sink().isOpen());
            yes(!slot.use(owner,fd->{throw new AssertionError("old callback dispatched");}));
            slot.stop(owner);yes(newSession.pipe.sink().isOpen());slot.stop(nextOwner);
            yes(retainedTun.pipe.source().isOpen() && independentGuard.pipe.source().isOpen());
        }
    }

    public static void main(String[] args) throws Exception {
        guardRaces();endpointTransfers();
        System.out.println("PASS: "+checks+" ownership assertions; real OS pipes; zero Android/network calls");
    }
}

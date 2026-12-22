package com.lalune.uiqa

import java.io.*
import java.util.concurrent.*
import java.util.concurrent.atomic.*
import kotlin.concurrent.thread

// Fake peer does not allocate or connect any network socket. A remote UI close
// does not mark the stream's *local* end closed; a subsequent write reports it.
class Socket {
    val locallyClosed=AtomicBoolean(false);val calls=AtomicInteger(0);val closedSignal=CountDownLatch(1);val headerGate=CountDownLatch(1)
    val isClosed:Boolean get()=locallyClosed.get()
    fun close(){if(locallyClosed.compareAndSet(false,true)){calls.incrementAndGet();closedSignal.countDown();headerGate.countDown()}}
}
class Sink(val socket:Socket): OutputStream(){
    val disconnected=AtomicBoolean(false);val writes=AtomicInteger(0);val failures=AtomicInteger(0)
    val started=CountDownLatch(1);val wroteHeaders=CountDownLatch(1);val heartbeat=CountDownLatch(1)
    val blockHeader=AtomicBoolean(false);private val bytes=ByteArrayOutputStream()
    override fun write(n:Int)=write(byteArrayOf(n.toByte()),0,1)
    override fun write(b:ByteArray,o:Int,n:Int){
        started.countDown()
        if(blockHeader.get())check(socket.headerGate.await(7,TimeUnit.SECONDS)){"fixture header wasn't released"}
        if(disconnected.get()||socket.isClosed){failures.incrementAndGet();throw IOException("fixture peer closed")}
        synchronized(bytes){bytes.write(b,o,n)}
        writes.incrementAndGet()
        val data=contents()
        if(data.contains("\r\n\r\n"))wroteHeaders.countDown()
        if(data.contains("keep-alive\n\n")||data.contains("{\"type\":\"ping\"}\n\n"))heartbeat.countDown()
    }
    fun contents():String=synchronized(bytes){bytes.toString("UTF-8")}
}
object Log{fun e(t:String,m:String){}}
class JSONObject{private val map=linkedMapOf<String,Any>();fun put(k:String,v:Any):JSONObject{map[k]=v;return this};fun keys()=map.keys.iterator();fun get(k:String)=map.getValue(k);override fun toString()=map.entries.joinToString(",","{","}"){"\""+it.key+"\":\""+it.value+"\""}}
class Runtime{fun destroy(){}}
class Backend{
 val TAG="fixture";@Volatile var running=true
 private val eventSubscribers=CopyOnWriteArrayList<EventStream>()
 val count get()=eventSubscribers.size
 // Test-only observability. Wait for the post-flush state, not the mock writer's first byte.
 fun published(socket:Socket):Boolean=eventSubscribers.any {
    val c=it.javaClass
    val owner=c.getDeclaredField("socket").apply{isAccessible=true}.get(it)
    owner===socket && c.getDeclaredField("headersSent").apply{isAccessible=true}.getBoolean(it)
 }
 fun notifyOnce(){emit("fixture",JSONObject())}
 fun stopSocks5(){};var luaRuntime:Runtime?=null;var httpServer:Socket?=null;fun unregisterVpnReceiver(){}
 fun show(logs:Boolean,s:Socket,w:OutputStreamWriter){if(logs)handleLogsSse(s,w) else handleSse(s,w)}

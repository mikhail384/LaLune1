class View(val b:Backend,val logs:Boolean,block:Boolean=false){
 val socket=Socket();val sink=Sink(socket).apply{blockHeader.set(block)}
 val exception=java.util.concurrent.atomic.AtomicReference<Throwable?>()
 val handler=thread(start=false,isDaemon=true,name="fixture-ui") {
  try{b.show(logs,socket,OutputStreamWriter(sink,Charsets.UTF_8))}catch(t:Throwable){exception.set(t)}
 }
 init{handler.start()}
 fun ready(){check(sink.wroteHeaders.await(5,TimeUnit.SECONDS));val until=System.nanoTime()+TimeUnit.SECONDS.toNanos(2)
   while(!b.published(socket)&&System.nanoTime()<until)Thread.sleep(1);check(b.published(socket))}
 fun joined(ms:Long=2500){handler.join(ms);check(!handler.isAlive){"handler didn't exit"};exception.get()?.let{throw it}}
 fun force(){socket.close();handler.interrupt();handler.join(2000)}
}
fun main(){
 val red=System.getProperty("r9.red")=="true"
 fun beforeHeader(logs:Boolean,old:Boolean) {
    val b=Backend();val pending=View(b,logs,true);check(pending.sink.started.await(2,TimeUnit.SECONDS))
    val ready=View(b,!logs);val entered=CountDownLatch(1);val emitted=CountDownLatch(1)
    val error=AtomicReference<Throwable?>()
    var em:Thread?=null
    try {
       ready.ready();check(b.count==2&&!b.published(pending.socket))
       em=thread(isDaemon=true,name="fixture-broadcast"){entered.countDown();try{b.notifyOnce()}catch(t:Throwable){error.set(t)}finally{emitted.countDown()}}
       check(entered.await(2,TimeUnit.SECONDS))
       if(old){
          // Positively observe this thread blocked on the monitor of the first subscriber.
          val until=System.nanoTime()+TimeUnit.SECONDS.toNanos(3)
          while(!(em.state==Thread.State.BLOCKED && em.stackTrace.any{it.methodName=="send"&&it.className.endsWith("EventStream")}) && System.nanoTime()<until)Thread.sleep(1)
          check(em.state==Thread.State.BLOCKED&&emitted.count==1L&&!ready.sink.contents().contains("data:")&&pending.sink.contents().isEmpty())
          println("RED R8: "+(if(logs)"log" else "event")+" pending header blocks emit; ready sibling has no event")
       }else{
          check(emitted.await(2,TimeUnit.SECONDS));error.get()?.let{throw it}
          check(ready.sink.contents().contains("data: {\"type\":\"fixture\"}") && pending.sink.contents().isEmpty())
       }
       pending.socket.headerGate.countDown();pending.ready();check(emitted.await(2,TimeUnit.SECONDS))
       check(pending.sink.contents().substringBefore("\r\n\r\n").contains("HTTP/1.1 200 OK"))
       if(!old)check(pending.sink.contents().substringAfter("\r\n\r\n").isEmpty())
       b.notifyOnce()
       val f="data: {\"type\":\"fixture\"}\n\n"
       check(ready.sink.contents().substringAfter("\r\n\r\n")==f+f)
       check(pending.sink.contents().substringAfter("\r\n\r\n")==(if(old) f+f else f))
    }finally{b.stop();pending.socket.headerGate.countDown();em?.join(2000);pending.force();ready.force()}
 }
 if(red){beforeHeader(false,true);beforeHeader(true,true);println("PASS: reproduced both R8 blocked-header cases");return}
 var n=0; fun checkCase(f:()->Unit){f();n++}
 for(logs in listOf(false,true))checkCase{beforeHeader(logs,false)}
 checkCase {
    val pool=Executors.newFixedThreadPool(3)
    try{
       repeat(24){ i->
          val b=Backend();val socket=Socket();val sink=Sink(socket).apply{blockHeader.set(true)}
          val gate=CountDownLatch(1)
          val show=pool.submit{gate.await();b.show(i%2==0,socket,OutputStreamWriter(sink,Charsets.UTF_8))}
          val stop=pool.submit{gate.await();b.stop()}
          val ev=pool.submit{gate.await();b.notifyOnce()}
          gate.countDown();show.get(4,TimeUnit.SECONDS);ev.get(2,TimeUnit.SECONDS);stop.get(2,TimeUnit.SECONDS)
          check(b.count==0&&socket.isClosed&&socket.calls.get()==1)
       }
    }finally{pool.shutdownNow()}
 }
 checkCase {
    val pool=Executors.newFixedThreadPool(2)
    try{
       repeat(24){i->
          val b=Backend();val pending=View(b,i%2==0,true);check(pending.sink.started.await(2,TimeUnit.SECONDS));val other=View(b,i%2!=0)
          try{
             other.ready();val gate=CountDownLatch(1)
             val publish=pool.submit{gate.await();pending.socket.headerGate.countDown()}
             val event=pool.submit{gate.await();b.notifyOnce()}
             gate.countDown();publish.get(2,TimeUnit.SECONDS);event.get(2,TimeUnit.SECONDS);pending.ready()
             val f="data: {\"type\":\"fixture\"}\n\n"
             val p=pending.sink.contents()
             check(p.startsWith("HTTP/1.1 200 OK\r\n")&&p.substringAfter("\r\n\r\n") in listOf("",f))
             check(other.sink.contents().substringAfter("\r\n\r\n")==f)
             b.stop();pending.joined();other.joined();check(b.count==0&&pending.socket.calls.get()==1&&other.socket.calls.get()==1)
          }finally{b.stop();pending.force();other.force()}
       }
    }finally{pool.shutdownNow()}
 }
 for(logs in listOf(false,true)) checkCase{
  val b=Backend();val v=View(b,logs)
  try{v.ready();b.notifyOnce();check(v.sink.contents().endsWith("data: {\"type\":\"fixture\"}\n\n"))
      v.sink.disconnected.set(true);b.notifyOnce();v.joined()
      check(b.count==0&&v.socket.calls.get()==1&&v.sink.failures.get()==1)
      b.notifyOnce();check(v.sink.failures.get()==1)
  }finally{b.stop();v.force()}
 }
 checkCase {
  val b=Backend();val v=View(b,false);val other=View(b,true)
  try{v.ready();other.ready();v.sink.disconnected.set(true);b.notifyOnce();v.joined()
      check(b.count==1&&other.handler.isAlive&&!other.socket.isClosed)
      check(other.sink.contents().contains("data: {\"type\":\"fixture\"}"));b.stop();other.joined();check(b.count==0)
  }finally{b.stop();v.force();other.force()}
 }
 checkCase {
  val b=Backend();val v=View(b,false,true)
  try{check(v.sink.started.await(2,TimeUnit.SECONDS));check(b.count==1)
      val stop=thread(isDaemon=true){b.stop()};stop.join(1500);check(!stop.isAlive);v.joined();check(v.socket.calls.get()==1&&b.count==0)
  }finally{b.stop();v.force()}
 }
 checkCase{
  val b=Backend();b.stop();val v=View(b,true)
  try{v.joined();check(v.sink.writes.get()==0&&v.socket.calls.get()==1&&b.count==0)}finally{v.force()}
 }
 checkCase{
  val b=Backend();val v=View(b,false)
  try{v.ready();v.handler.interrupt();v.joined();check(v.socket.calls.get()==1&&b.count==0)}
  finally{b.stop();v.force()}
 }
 checkCase{
  val be=Backend();val bl=Backend();val bd=Backend()
  val e=View(be,false);val l=View(bl,true);val died=View(bd,true)
  try{
   e.ready();l.ready();died.ready();died.sink.disconnected.set(true)
   check(e.sink.heartbeat.await(20,TimeUnit.SECONDS));check(l.sink.heartbeat.await(4,TimeUnit.SECONDS))
   died.joined(5000);check(bd.count==0&&died.sink.failures.get()==1)
   check(e.sink.contents().endsWith("data: {\"type\":\"ping\"}\n\n"))
   check(l.sink.contents().endsWith(": keep-alive\n\n")&&!l.sink.contents().contains("data:"))
   check(e.sink.contents().contains("Access-Control-Allow-Origin: *\r\n")&&!l.sink.contents().contains("Access-Control-Allow-Origin"))
   be.stop();bl.stop();e.joined();l.joined();check(be.count==0&&bl.count==0)
  }finally{be.stop();bl.stop();bd.stop();e.force();l.force();died.force()}
 }
 println("PASS: $n local UI subscription scenarios: original 7 + 2 blocked-header regressions + 2 race suites (48 traces). Actual 15s heartbeat; no network")
}

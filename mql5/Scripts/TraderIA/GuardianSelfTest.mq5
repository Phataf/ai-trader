//+------------------------------------------------------------------+
//| TraderIA guardian - self test of the protocol, of the lock rule  |
//| and of the exclusivity lease rule inside the real MQL5 runtime.  |
//| It sends no request, touches no terminal variable, reads no      |
//| account data and writes no file. Result: "self test" lines in    |
//| the Experts journal. The lease cases are those of                |
//| tests/guardian_lease_support.py (tests/unit/test_mql5_guardian_  |
//| p1_p2.py checks them against it).                                |
//+------------------------------------------------------------------+
#property copyright "TraderIA"

#include <TraderIA/Protocol.mqh>
#include <TraderIA/LockRule.mqh>
#include <TraderIA/LeaseRule.mqh>

int g_checks=0;
int g_failures=0;

void Check(const bool passed,const string name)
  {
   g_checks++;
   if(passed)
      return;
   g_failures++;
   Print("self test FAILED: ",name);
  }

LockRecord MakeLock(const int level,const string since)
  {
   LockRecord lock;
   ClearLock(lock);
   lock.level=level;
   lock.since=since;
   if(level!=LEVEL_NONE)
      lock.origin="GUARDIAN";
   return lock;
  }

//--- one pass of the rule; seq<0: no heartbeat (MQL5 takes no temporary by reference, hence this helper)
LOCK_STEP Pass(CLockMemory &memory,const bool readable,const LockRecord &found,const long seq,const datetime written,
               const int level,const datetime now)
  {
   BeatRecord beat;
   beat.valid=seq>=0;
   beat.seq=seq;
   beat.written=written;
   beat.level=level;
   return memory.Step(readable,found,beat,now);
  }

void TestJson()
  {
   CJsonReader json;
   string word;
   long number=0;
   double value=0.0;
   Check(json.Parse("{\"a\":1,\"b\":{\"c\":\"x\\\"\\u00e9\\n\"},\"d\":[5,6],\"e\":null,\"f\":\"120.5\"}"),"json valid");
   Check(json.Count()==6,"json count");
   Check(json.Integer("a",number) && number==1,"json integer");
   Check(json.Text("b.c",word) && StringLen(word)==4 && StringGetCharacter(word,2)==233,"json escapes");
   Check(json.Integer("d.1",number) && number==6,"json array");
   Check(json.IsNull("e") && !json.IsNull("a"),"json null");
   Check(json.Decimal("f",value) && value==120.5,"json decimal");
   Check(!json.Parse("{\"a\":1,\"a\":2}"),"json duplicate key");
   Check(!json.Parse("{\"a\":1} x"),"json trailing text");
   Check(!json.Parse("{\"a\":1"),"json truncated");
   Check(!json.Parse("{\"a\":-1}"),"json negative");
   Check(!json.Parse("[]") && !json.Parse("") && !json.Parse("null"),"json not an object");
   Check(json.Parse("{\"a\":"+JsonText(word)+"}"),"json own escapes");
   string again;
   Check(json.Text("a",again) && again==word,"json round trip");
  }

void TestTime()
  {
   datetime value=0;
   datetime later=0;
   Check(ParseUtc("2026-12-13T04:05:06Z",value) && FormatUtc(value)=="2026-12-13T04:05:06Z","time round trip");
   Check(ParseUtc("2026-12-13T04:05:06.999999Z",later) && later==value,"time rounded down");
   Check(!ParseUtc("2026-12-13T04:05:06",value),"time without zone");
   Check(!ParseUtc("2026-12-13T04:05:06+01:00",value),"time with an offset");
   Check(!ParseUtc("2026-13-13T04:05:06Z",value),"time impossible");
  }

void TestHash()
  {
   uchar data[];
   StringToCharArray("abc",data,0,3,CP_UTF8);
   Check(Sha256Hex(data)=="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad","sha256");
  }

void TestLockRule()
  {
   LockRecord none=MakeLock(LEVEL_NONE,"");
   LockRecord pause=MakeLock(LEVEL_PAUSE,"p");
   LockRecord strong=MakeLock(LEVEL_CLOSE,"a");
   LockRecord other=MakeLock(LEVEL_CLOSE,"b");

   CLockMemory unseen;
   unseen.Hold(strong,100);
   Check(Pass(unseen,true,none,1,105,LEVEL_NONE,105)==LOCK_REWRITE,"not acknowledged: rewritten at once");
   unseen.Rewritten();
   Check(Pass(unseen,true,none,2,110,LEVEL_NONE,110)==LOCK_REWRITE,"truthful NONE beats confirm nothing");
   Check(unseen.Level()==LEVEL_CLOSE,"still held");

   CLockMemory same_second;
   same_second.Hold(strong,100);
   Pass(same_second,true,strong,1,100,LEVEL_CLOSE,100);
   Check(Pass(same_second,true,none,-1,0,LEVEL_NONE,101)==LOCK_REWRITE,"beat of the same second acknowledges nothing");

   CLockMemory followed;
   followed.Hold(strong,100);
   Check(Pass(followed,true,strong,1,105,LEVEL_CLOSE,105)==LOCK_KEPT,"acknowledged");
   Check(Pass(followed,true,none,1,105,LEVEL_CLOSE,106)==LOCK_KEPT,"drop noticed");
   Check(Pass(followed,true,none,2,110,LEVEL_NONE,110)==LOCK_KEPT,"one confirmation");
   Check(Pass(followed,true,none,2,110,LEVEL_NONE,111)==LOCK_KEPT,"same beat counted once");
   Check(Pass(followed,true,none,3,115,LEVEL_NONE,115)==LOCK_DROPPED,"two confirmations");
   Check(followed.Level()==LEVEL_NONE,"released");

   CLockMemory weaker;
   weaker.Hold(strong,100);
   Pass(weaker,true,strong,1,105,LEVEL_CLOSE,105);
   Pass(weaker,true,pause,1,105,LEVEL_CLOSE,106);
   Pass(weaker,true,pause,2,110,LEVEL_PAUSE,110);
   Check(Pass(weaker,true,pause,3,115,LEVEL_PAUSE,115)==LOCK_DROPPED && weaker.Level()==LEVEL_PAUSE,"lowered to the remaining stop");

   CLockMemory silence;
   silence.Hold(strong,100);
   Pass(silence,true,strong,1,105,LEVEL_CLOSE,105);
   Pass(silence,true,none,-1,0,LEVEL_NONE,106);
   Check(Pass(silence,true,none,-1,0,LEVEL_NONE,120)==LOCK_KEPT,"14 s of silence");
   Check(Pass(silence,true,none,-1,0,LEVEL_NONE,121)==LOCK_REWRITE,"15 s of silence: rewritten");

   CLockMemory renewed;
   renewed.Hold(strong,100);
   Pass(renewed,true,strong,1,105,LEVEL_CLOSE,105);
   Check(Pass(renewed,true,other,1,105,LEVEL_CLOSE,106)==LOCK_TAKEN,"new event taken");
   Check(Pass(renewed,true,none,1,105,LEVEL_CLOSE,107)==LOCK_REWRITE,"new event needs its own acknowledgement");

   CLockMemory doubtful;
   doubtful.Hold(strong,100);
   Pass(doubtful,true,strong,1,105,LEVEL_CLOSE,105);
   Check(Pass(doubtful,false,none,2,110,LEVEL_NONE,110)==LOCK_KEPT && doubtful.Level()==LEVEL_CLOSE,"unreadable file: memory stands");
  }

void TestLeaseRule()
  {
   long largest=LeaseWord(LEASE_TOKEN_LIMIT-1,LEASE_EXPIRY_SPAN-1);
   Check(LeaseToken(largest)==LEASE_TOKEN_LIMIT-1 && LeaseExpiry(largest)==LEASE_EXPIRY_SPAN-1,"lease word packing");
   Check((long)(double)largest==largest,"lease word exact in a double");
   Check(!LeaseValid(0) && !LeaseValid(-1) && !LeaseValid(5) && LeaseValid(LeaseWord(1,0)),"lease word validity");

   Check(LeaseAction(LEASE_WAITING,1,0,0,100)==LEASE_ACQUIRE,"free: acquired");
   Check(LeaseAction(LEASE_WAITING,2,0,LeaseWord(1,110),100)==LEASE_REFUSE,"held by another: refused");
   Check(LeaseAction(LEASE_WAITING,2,0,LeaseWord(1,110),109)==LEASE_REFUSE,"one second before the expiry: refused");
   Check(LeaseAction(LEASE_WAITING,2,0,LeaseWord(1,110),110)==LEASE_ACQUIRE,"expired: taken over");
   Check(LeaseAction(LEASE_WAITING,1,0,LeaseWord(1,110),100)==LEASE_ACQUIRE,"its own token: taken back");
   Check(LeaseAction(LEASE_WAITING,2,0,-1,1000000)==LEASE_REFUSE,"unknown value: never taken");
   Check(LeaseAction(LEASE_WAITING,2,0,5,1000000)==LEASE_REFUSE,"token zero: never taken");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),LeaseWord(1,110),105)==LEASE_RENEW,"own word: renewed");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),LeaseWord(1,110),500)==LEASE_RENEW,"late but untouched: renewed");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),LeaseWord(2,140),130)==LEASE_LOSE,"taken over: lost");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),0,105)==LEASE_LOSE,"freed by another: lost");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),-1,105)==LEASE_LOSE,"overwritten with an unknown value: lost");
   Check(LeaseAction(LEASE_OWNER,1,LeaseWord(1,110),LeaseWord(1,120),105)==LEASE_LOSE,"another word: lost");
   Check(LeaseAction(LEASE_LOST,1,LeaseWord(1,110),0,200)==LEASE_STAY_LOST,"lost for good, even when free");
   Check(LeaseAction(LEASE_LOST,1,LeaseWord(1,110),LeaseWord(1,110),105)==LEASE_STAY_LOST,"lost for good, own word");
  }

void OnStart()
  {
   TestJson();
   TestTime();
   TestHash();
   TestLockRule();
   TestLeaseRule();
   Print("self test: ",IntegerToString(g_checks)," checks, ",IntegerToString(g_failures)," failed");
  }
//+------------------------------------------------------------------+

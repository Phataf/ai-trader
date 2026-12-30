//+------------------------------------------------------------------+
//| TraderIA guardian - self test of the protocol, of the lock and   |
//| silence rules,                                                   |
//| of the exclusivity lease rule and of the request quota rule      |
//| inside the real MQL5 runtime.                                    |
//| It sends no request, touches no terminal variable, reads no      |
//| account data and writes no file. Result: "self test" lines in    |
//| the Experts journal. The lease cases are those of                |
//| tests/guardian_lease_support.py (tests/unit/test_mql5_guardian_  |
//| p1_p2.py checks them against it); the quota cases are those of   |
//| tests/guardian_quota_support.py (checked by tests/unit/test_mql5_|
//| guardian_quota_source.py); the lock cases are played by          |
//| tests/guardian_lock_support.py (tests/unit/test_mql5_guardian_   |
//| protocol_2.py); the silence cases by                             |
//| tests/guardian_silence_support.py (tests/unit/test_mql5_guardian_|
//| silence_source.py).                                              |
//+------------------------------------------------------------------+
#property copyright "TraderIA"

#include <TraderIA/Protocol.mqh>
#include <TraderIA/LockRule.mqh>
#include <TraderIA/LeaseRule.mqh>
#include <TraderIA/QuotaRule.mqh>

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

//--- "origin/since", or "-" for no lock
LockRecord CaseLock(const string level,const string name)
  {
   LockRecord lock;
   ClearLock(lock);
   string parts[];
   lock.level=(int)StringToInteger(level);
   if(lock.level!=LEVEL_NONE && StringSplit(name,'/',parts)==2)
     {
      lock.origin=parts[0];
      lock.since=parts[1];
     }
   return lock;
  }

string StepName(const LOCK_STEP step)
  {
   if(step==LOCK_TAKEN)
      return "TAKEN";
   if(step==LOCK_DROPPED)
      return "DROPPED";
   if(step==LOCK_REWRITE)
      return "REWRITE";
   return "KEPT";
  }

//--- plays one case, steps separated by ";" and fields by ",":
//---   H,level,lock,now                                       the guardian holds this lock since now
//---   S,readable,level,lock,seq,written,beat level,seen,now  one pass; seq -1: no heartbeat; seen "-": lock_seen null
//---   R                                                      the held lock was written again
//--- gives the outcome of each pass, then the level and the name of the lock held at the end
string LockCase(const string script)
  {
   CLockMemory memory;
   string steps[];
   string outcomes="";
   int count=StringSplit(script,';',steps);
   for(int i=0; i<count; i++)
     {
      string fields[];
      int used=StringSplit(steps[i],',',fields);
      if(fields[0]=="R")
        {
         memory.Rewritten();
         continue;
        }
      if(fields[0]=="H" && used==4)
        {
         LockRecord lock=CaseLock(fields[1],fields[2]);
         memory.Hold(lock,(datetime)StringToInteger(fields[3]));
         continue;
        }
      if(fields[0]!="S" || used!=9)
         return "BAD_CASE";
      LockRecord found=CaseLock(fields[2],fields[3]);
      BeatRecord beat;
      ClearSeen(beat);
      beat.able=false;
      beat.valid=fields[4]!="-1";
      beat.seq=StringToInteger(fields[4]);
      beat.written=(datetime)StringToInteger(fields[5]);
      beat.level=(int)StringToInteger(fields[6]);
      string named[];
      if(fields[7]!="-" && StringSplit(fields[7],'/',named)==2)
        {
         beat.has_seen=true;
         beat.seen_origin=named[0];
         beat.seen_since=named[1];
        }
      LOCK_STEP step=memory.Step(fields[1]=="1",found,beat,(datetime)StringToInteger(fields[8]));
      outcomes+=(outcomes=="" ? "" : ",")+StepName(step);
     }
   LockRecord held;
   memory.Held(held);
   string name="-";
   if(held.level!=LEVEL_NONE)
      name=held.origin+"/"+held.since;
   return outcomes+":"+IntegerToString(held.level)+":"+name;
  }

//--- plays one case, steps separated by ";" and fields by ",": passes, milliseconds each, state of a new heartbeat at
//--- each of them ("-": none), 1 when the market is surely closed, positions and orders to close. Starts at 0.
//--- gives the outcome of the last pass of each step (EARLY: it acted before), then the milliseconds counted
string SilenceCase(const long stale_seconds,const string script)
  {
   SilenceRecord silence;
   SilenceStart(silence,0);
   long now=0;
   string steps[];
   string outcomes="";
   int count=StringSplit(script,';',steps);
   for(int i=0; i<count; i++)
     {
      string fields[];
      if(StringSplit(steps[i],',',fields)!=5)
         return "BAD_CASE";
      int passes=(int)StringToInteger(fields[0]);
      string outcome="WAIT";
      for(int j=0; j<passes; j++)
        {
         now+=StringToInteger(fields[1]);
         SilencePass(silence,now,AbleState(fields[2]),fields[3]=="1");
         if(SilenceActs(silence,stale_seconds,(int)StringToInteger(fields[4])))
            outcome=j+1==passes && outcome=="WAIT" ? "ACT" : "EARLY";
        }
      outcomes+=(outcomes=="" ? "" : ",")+outcome;
     }
   return outcomes+":"+IntegerToString(silence.counted_ms);
  }

bool ScheduleCase(const long second,const string opened,const string ended,const int week)
  {
   long from[];
   long to[];
   Longs(opened,from);
   Longs(ended,to);
   return ScheduleClosed(second,from,to,week);
  }

BeatRecord CaseBeat(const bool valid,const long seq,const long written,const string state)
  {
   BeatRecord beat;
   ClearSeen(beat);
   beat.valid=valid;
   beat.seq=seq;
   beat.written=(datetime)written;
   beat.level=LEVEL_NONE;
   beat.able=AbleState(state);
   return beat;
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
   Check(LockCase("H,2,G/a,100;S,1,0,-,1,105,0,-,105;R;S,1,0,-,2,110,0,-,110")
         =="REWRITE,REWRITE:2:G/a","not acknowledged: rewritten at once, NONE beats confirm nothing");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,100,2,G/a,100;S,1,0,-,-1,0,0,-,101")
         =="KEPT,REWRITE:2:G/a","beat of the same second acknowledges nothing");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,1,0,-,1,105,2,G/a,106;S,1,0,-,2,110,0,-,110;"
                  +"S,1,0,-,2,110,0,-,111;S,1,0,-,3,115,0,-,115")
         =="KEPT,KEPT,KEPT,KEPT,DROPPED:0:-","named, then two confirmations: released");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,1,1,G/p,1,105,2,G/a,106;"
                  +"S,1,1,G/p,2,110,1,G/p,110;S,1,1,G/p,3,115,1,G/p,115")
         =="KEPT,KEPT,KEPT,DROPPED:1:G/p","lowered to the remaining stop");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,1,0,-,-1,0,0,-,106;S,1,0,-,-1,0,0,-,120;"
                  +"S,1,0,-,-1,0,0,-,121")
         =="KEPT,KEPT,KEPT,REWRITE:2:G/a","15 s of silence: rewritten");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,1,2,G/b,1,105,2,G/a,106;S,1,0,-,1,105,2,G/a,107")
         =="KEPT,TAKEN,REWRITE:2:G/b","new event needs its own acknowledgement");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,0,0,-,2,110,0,-,110")
         =="KEPT,KEPT:2:G/a","unreadable file: memory stands");
   Check(LockCase("H,2,G/a,100;S,1,0,-,1,105,2,O/x,105;R;S,1,0,-,2,110,2,O/x,110;R;S,1,0,-,3,115,0,-,115;R;"
                  +"S,1,0,-,4,120,0,-,120")
         =="REWRITE,REWRITE,REWRITE,REWRITE:2:G/a","unseen lock, other stop active then lifted");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,-,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a","same level, no lock named: not acknowledged");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,G/b,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a","same origin, other instant");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,O/a,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a","same instant, other origin");
   Check(LockCase("H,2,G/a.100000Z,100;S,1,2,G/a.100000Z,1,105,2,G/a.900000Z,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a.100000Z","same second, other fraction");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,2,g/a,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a","other case of the origin");
   Check(LockCase("H,2,G/a,100;S,1,2,G/a,1,105,1,G/a,105;S,1,0,-,2,110,0,-,110")
         =="KEPT,REWRITE:2:G/a","named with a weaker level: not acknowledged");
   Check(LockCase("S,1,2,O/x,1,105,2,O/x,105;S,1,2,O/x,2,110,2,O/x,110;S,1,0,-,3,115,0,-,115;"
                  +"S,1,0,-,4,120,0,-,120;S,1,0,-,5,125,0,-,125")
         =="TAKEN,KEPT,KEPT,KEPT,DROPPED:0:-","lock of the connector: taken, named, released");
   Check(OwnLockOrigin(3,5000000)=="GUARDIAN-3-5000000","own origin: instance and monotonic clock");
   Check(OwnLockOrigin(3,5000001)!=OwnLockOrigin(3,5000000) && OwnLockOrigin(4,5000000)!=OwnLockOrigin(3,5000000),
         "own origin: one per event");
  }

void TestBeatAge()
  {
   Check(PublishedBeatAge(false,0)==601,"beat age: never seen, at the start");
   Check(PublishedBeatAge(false,60)==601,"beat age: never seen, at the usual threshold");
   Check(PublishedBeatAge(false,600)==601,"beat age: never seen, at the largest threshold");
   Check(PublishedBeatAge(false,601)==601,"beat age: never seen, just above");
   Check(PublishedBeatAge(false,5000)==5000,"beat age: never seen, a longer wait is not hidden");
   Check(PublishedBeatAge(true,0)==0,"beat age: seen, just written");
   Check(PublishedBeatAge(true,61)==61,"beat age: seen, real age");
  }

void TestSilenceRule()
  {
   Check(AbleState("CONNECTED"),"silence: connected is able to act");
   Check(AbleState("DEGRADED"),"silence: degraded is able to act");
   Check(!AbleState("STARTING"),"silence: starting is no sign of life");
   Check(!AbleState("PAUSED"),"silence: paused is no sign of life");
   Check(!AbleState("STOPPING"),"silence: stopping is no sign of life");
   BeatRecord none=CaseBeat(false,0,0,"-");
   BeatRecord first=CaseBeat(true,7,1000,"CONNECTED");
   BeatRecord next=CaseBeat(true,8,1005,"CONNECTED");
   BeatRecord starting=CaseBeat(true,1,1005,"STARTING");
   BeatRecord again=CaseBeat(true,7,2000,"DEGRADED");
   Check(SignOfLife(none,first),"silence: first heartbeat read");
   Check(!SignOfLife(first,first),"silence: the same heartbeat read again proves nothing");
   Check(SignOfLife(first,next),"silence: next heartbeat");
   Check(SignOfLife(first,again),"silence: same number after a restart, other instant");
   Check(!SignOfLife(first,starting),"silence: new, but not able to act");

   Check(SilenceCase(600,"599,1000,-,0,1;1,1000,-,0,1")=="WAIT,ACT:600000","silence: terminal started first");
   Check(SilenceCase(600,"30,1000,-,0,1;1,1000,CONNECTED,0,1")=="WAIT,WAIT:0","silence: then the program");
   Check(SilenceCase(600,"1,3600000,-,0,1;1,1000,CONNECTED,0,1")=="WAIT,WAIT:0","silence: asleep, program alive");
   Check(SilenceCase(600,"1,3600000,-,0,1;594,1000,-,0,1;1,1000,-,0,1")=="WAIT,WAIT,ACT:600000",
         "silence: asleep, program dead");
   Check(SilenceCase(600,"5000,1000,-,0,0")=="WAIT:5000000","silence: nothing to close");
   Check(SilenceCase(600,"5000,1000,-,0,0;1,1000,-,0,1")=="WAIT,ACT:5001000","silence: a position appears");
   Check(SilenceCase(600,"300,1000,-,0,1;9000,1000,-,1,1")=="WAIT,WAIT:300000","silence: closed, the count holds");
   Check(SilenceCase(600,"300,1000,-,0,1;9000,1000,-,1,1;300,1000,-,0,1")=="WAIT,WAIT,ACT:600000",
         "silence: reopened, the count goes on");
   Check(SilenceCase(600,"300,1000,-,0,1;1,1000,STARTING,0,1;299,1000,-,0,1")=="WAIT,WAIT,ACT:600000",
         "silence: failed starts postpone nothing");
   Check(SilenceCase(600,"300,1000,-,0,1;1,1000,PAUSED,0,1;299,1000,-,0,1")=="WAIT,WAIT,ACT:600000",
         "silence: paused");
   Check(SilenceCase(600,"300,1000,-,0,1;1,1000,STOPPING,0,1;299,1000,-,0,1")=="WAIT,WAIT,ACT:600000",
         "silence: stopping");
   Check(SilenceCase(600,"5000,1000,DEGRADED,0,1")=="WAIT:0","silence: degraded");
   Check(SilenceCase(600,"120,10000,-,0,1")=="ACT:600000","silence: a slow guardian counts slower");
   Check(SilenceCase(600,"10,1000,-,0,1;1,-60000,-,0,1;1,1000,-,0,1")=="WAIT,WAIT,WAIT:11000",
         "silence: an earlier instant counts nothing");
   Check(SilenceCase(15,"14,1000,-,0,1;1,1000,-,0,1")=="WAIT,ACT:15000","silence: smallest threshold");

   Check(ScheduleCase(43200,"","",5),"schedule: empty day of a readable week");
   Check(!ScheduleCase(43200,"","",0),"schedule: no session in the week, unreadable");
   Check(ScheduleCase(3599,"3600","86400",5),"schedule: one second before");
   Check(!ScheduleCase(3600,"3600","86400",5),"schedule: first second");
   Check(!ScheduleCase(86399,"3600","86400",5),"schedule: ends at 24:00");
   Check(!ScheduleCase(86399,"3600","0",5),"schedule: midnight written as zero");
   Check(ScheduleCase(86000,"3600","86000",5),"schedule: the end is excluded");
   Check(!ScheduleCase(85999,"3600","86000",5),"schedule: last second");
   Check(ScheduleCase(43200,"0,46800","39600,86400",10),"schedule: between two sessions");
   Check(!ScheduleCase(50000,"0,46800","39600,86400",10),"schedule: second session");
   Check(!ScheduleCase(43200,"0","",5),"schedule: incomplete reading");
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

//--- comma-separated integers, "" for none (MQL5 takes no array literal as an argument)
void Longs(const string text,long &values[])
  {
   string parts[];
   int count=text=="" ? 0 : StringSplit(text,',',parts);
   ArrayResize(values,count);
   for(int i=0; i<count; i++)
      values[i]=StringToInteger(parts[i]);
  }

string Joined(const long &values[])
  {
   string text="";
   for(int i=0; i<ArraySize(values); i++)
      text+=(i==0 ? "" : ",")+IntegerToString(values[i]);
   return text;
  }

//--- the closed reason of a blackout, or RESUMED: and the window
string QuotaCase(const bool present,const bool readable,const bool same_account,const bool version_ok,
                 const long alive_tick_ms,const long alive_utc_s,const long now_tick_ms,const long now_utc_s,
                 const string intents,const string intents_utc,const string starts_utc,const string starts_tick)
  {
   long intent_tick_ms[];
   long intent_utc_s[];
   long start_utc_s[];
   long start_tick_ms[];
   long window_tick_ms[];
   string reason;
   Longs(intents,intent_tick_ms);
   Longs(intents_utc,intent_utc_s);
   Longs(starts_utc,start_utc_s);
   Longs(starts_tick,start_tick_ms);
   QUOTA_START start=QuotaStart(present,readable,same_account,version_ok,alive_tick_ms,alive_utc_s,now_tick_ms,
                                now_utc_s,intent_tick_ms,intent_utc_s,start_utc_s,start_tick_ms,window_tick_ms,
                                reason);
   if(start==QUOTA_START_BLACKOUT)
      return ArraySize(window_tick_ms)==QUOTA_PER_MINUTE ? reason : "BAD_BLACKOUT_WINDOW";
   return "RESUMED:"+Joined(window_tick_ms);
  }

//--- the answer of QuotaTake, then the tokens left in thousandths and the window
string QuotaTakeCase(const double tokens,const long tokens_tick,const string window,const long now_tick_ms)
  {
   double left=tokens;
   long tick=tokens_tick;
   long window_tick_ms[];
   Longs(window,window_tick_ms);
   bool taken=QuotaTake(now_tick_ms,left,tick,window_tick_ms);
   return (taken ? "TAKEN:" : "REFUSED:")+IntegerToString((long)MathFloor(left*1000.0))+":"+Joined(window_tick_ms);
  }

void TestQuotaRule()
  {
   Check(QuotaCase(false,false,false,false,0,0,3602000,1800003602,"","","","")=="ABSENT","quota: no journal");
   Check(QuotaCase(true,false,false,false,0,0,3602000,1800003602,
                   "","","","")=="UNREADABLE","quota: unreadable journal");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003602,
                   "9000000","1800003590","1800003000","3000000")=="UNREADABLE",
         "quota: intent after the beat");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003602,
                   "-1","1800003590","1800003000","3000000")=="UNREADABLE",
         "quota: negative intent");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003602,
                   "3590000","","1800003000","3000000")==
         "UNREADABLE","quota: intents without their wall time, never truncated");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003602,"3590000","1800003590","1800003000",
                   "")=="UNREADABLE","quota: starts without their tick, never truncated");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003602,"3590000","1800003590","1800003000",
                   "-1")=="UNREADABLE","quota: negative start");
   Check(QuotaCase(true,true,true,false,3600000,1800003600,3602000,1800003602,
                   "3590000","1800003590","1800003000","3000000")=="VERSION",
         "quota: other version");
   Check(QuotaCase(true,true,false,true,3600000,1800003600,3602000,1800003602,
                   "3590000","1800003590","1800003000","3000000")=="OTHER_ACCOUNT",
         "quota: other account");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,1000,1800003600,
                   "3590000","1800003590","1800003000","3000000")=="HOST_RESTART",
         "quota: computer restarted");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003572,
                   "3590000","1800003590","1800003000","3000000")=="CLOCK_STEP",
         "quota: wall clock 30 s back");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003722,
                   "3590000","1800003590","1800003000","3000000")=="CLOCK_STEP",
         "quota: wall clock 120 s ahead");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003605,
                   "3590000","1800003590","1800003000","3000000")=="CLOCK_STEP",
         "quota: 3 s step, over the tolerance");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3602000,1800003603,
                   "3590000","1800003590","1800003000","3000000")==
         "RESUMED:3592000","quota: 1 s step, under the tolerance: resumed, 2 s younger");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,
                   3601000,1800003601,"3599000,3530000,3550000","1800003599,1800003530,1800003550","1800003000",
                   "3000000")==
         "RESUMED:3552000,3601000","quota: resumed, an old intent dropped, sorted");
   Check(QuotaCase(true,true,true,true,3600000,1800003600,3601000,1800003601,"","","1800003000","3000000")==
         "RESUMED:",
         "quota: resumed, nothing sent");
   Check(QuotaTakeCase(0.0,0,"",6666)=="REFUSED:999:","quota: no token before 6.667 s");
   Check(QuotaTakeCase(0.0,0,"",6667)=="TAKEN:0:6667","quota: one token at 6.667 s");
   Check(QuotaTakeCase(0.0,0,"",600000)=="TAKEN:0:600000","quota: burst of one only");
   Check(QuotaTakeCase(1.0,0,"0,0,0,0,0,0,0,0,0",59999)=="REFUSED:1000:0,0,0,0,0,0,0,0,0",
         "quota: nine in the minute");
   Check(QuotaTakeCase(1.0,0,"0,0,0,0,0,0,0,0,0",60000)=="TAKEN:0:60000","quota: the minute has slid");
   Check(QuotaTakeCase(1.0,5000,"",4000)=="TAKEN:0:4000","quota: an earlier instant adds no token");
   Check(!QuotaClockStepped(3600000,1800003600,3700000,1800003702),"quota: running, 2 s within the tolerance");
   Check(QuotaClockStepped(3600000,1800003600,3700000,1800003670),"quota: running, wall clock 30 s back");
  }

void OnStart()
  {
   TestJson();
   TestTime();
   TestHash();
   TestLockRule();
   TestBeatAge();
   TestSilenceRule();
   TestLeaseRule();
   TestQuotaRule();
   Print("self test: ",IntegerToString(g_checks)," checks, ",IntegerToString(g_failures)," failed");
  }
//+------------------------------------------------------------------+

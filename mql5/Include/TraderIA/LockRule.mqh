//+------------------------------------------------------------------+
//| TraderIA guardian - lock rule of mql5/README.md, as a pure       |
//| object: no file, no clock, no trading. Same behaviour as         |
//| LockMemory in tests/guardian_lock_support.py.                    |
//|                                                                  |
//| The guardian never lowers its lock alone. It drops one only if   |
//| the connector first named that very lock (acknowledgement, by    |
//| lock_seen, protocol 2), then confirmed the drop with two         |
//| distinct later heartbeats. Another lock of the same level        |
//| acknowledges nothing.                                            |
//|                                                                  |
//| Also the silence rule, same behaviour as                         |
//| tests/guardian_silence_support.py: how long the program has been |
//| silent, counted while the guardian runs.                         |
//+------------------------------------------------------------------+
#ifndef TRADERIA_LOCKRULE_MQH
#define TRADERIA_LOCKRULE_MQH

#include <TraderIA/Protocol.mqh>

#define CONFIRMING_BEATS 2
#define REWRITE_AFTER_SECONDS 15   // H-GUARD-03
#define SILENCE_STEP_MAX_MS 5000   // most a single pass can count: a sleep of the computer adds no more (H-GUARD-08)
#define DAY_SECONDS 86400

struct LockRecord
  {
   int               level;        // LEVEL_NONE: no lock
   string            since;        // kept as written: a rewritten lock must stay recognisable
   string            origin;
   string            reason;
  };

struct BeatRecord
  {
   bool              valid;
   long              seq;
   datetime          written;      // UTC, rounded down to the second
   int               level;
   bool              able;         // the program says it can act: AbleState
   bool              has_seen;     // lock_seen is not null
   string            seen_origin;  // the lock the connector names, both texts as written: never a converted date
   string            seen_since;
  };

enum LOCK_STEP
  {
   LOCK_KEPT,
   LOCK_TAKEN,                     // another lock, at least as strong, is now held
   LOCK_DROPPED,                   // a confirmed release was followed
   LOCK_REWRITE                    // the caller must write Held() again, then call Rewritten()
  };

void ClearLock(LockRecord &lock)
  {
   lock.level=LEVEL_NONE;
   lock.since="";
   lock.origin="";
   lock.reason="";
  }

bool SameLock(const LockRecord &a,const LockRecord &b)
  {
   return a.level==b.level && a.since==b.since && a.origin==b.origin && a.reason==b.reason;
  }

void ClearSeen(BeatRecord &beat)
  {
   beat.has_seen=false;
   beat.seen_origin="";
   beat.seen_since="";
  }

//--- does this heartbeat name this lock, and no other? The only place where a pair is compared
bool NamesLock(const BeatRecord &beat,const LockRecord &held)
  {
   return beat.has_seen && held.level!=LEVEL_NONE && beat.seen_origin==held.origin && beat.seen_since==held.since;
  }

//--- age of the heartbeat as the status publishes it. None seen since the start: more than any allowed threshold, so
//--- that the connector refuses entries. For the status only: the guardian decides its own lock on the real wait
long PublishedBeatAge(const bool seen,const long age)
  {
   if(!seen && age<=STALE_SECONDS_MAX)
      return STALE_SECONDS_MAX+1;
   return age;
  }

//--- origin of a lock set by the guardian: the number of its instance and the monotonic clock. A restart or a wall
//--- clock set back may bring an instant again, never this mark. At most 40 characters (LockFile.origin)
string OwnLockOrigin(const long token,const long now_ms)
  {
   return "GUARDIAN-"+IntegerToString(token)+"-"+IntegerToString(now_ms);
  }

//+------------------------------------------------------------------+
//| Silence of the program, for on_heartbeat_stale CLOSE_ALL. Time   |
//| is counted pass by pass on the monotonic clock, never read in    |
//| the heartbeat: neither a sleep, nor a clock set back, nor an old |
//| file closes anything. The count holds while the market is surely |
//| closed for everything there is to close.                         |
//+------------------------------------------------------------------+
struct SilenceRecord
  {
   long              last_ms;      // monotonic instant of the last pass
   long              counted_ms;
  };

//--- STARTING, STOPPING and PAUSED are no sign of life: such a program closes nothing
bool AbleState(const string state)
  {
   return state=="CONNECTED" || state=="DEGRADED";
  }

//--- a new heartbeat of a program able to act. last: the last one read, whatever its state and its date
bool SignOfLife(const BeatRecord &last,const BeatRecord &beat)
  {
   return beat.able && (!last.valid || beat.seq!=last.seq || beat.written!=last.written);
  }

void SilenceStart(SilenceRecord &silence,const long now_ms)
  {
   silence.last_ms=now_ms;
   silence.counted_ms=0;
  }

void SilencePass(SilenceRecord &silence,const long now_ms,const bool life,const bool closed)
  {
   long step=now_ms-silence.last_ms;
   silence.last_ms=now_ms;
   if(life)
     {
      silence.counted_ms=0;
      return;
     }
   if(closed || step<=0)
      return;
   silence.counted_ms+=step>SILENCE_STEP_MAX_MS ? SILENCE_STEP_MAX_MS : step;
  }

//--- to_close: positions and pending orders. Without any, never: a lock needs a signed document to leave
bool SilenceActs(const SilenceRecord &silence,const long stale_seconds,const int to_close)
  {
   return to_close>0 && silence.counted_ms>=stale_seconds*1000;
  }

//--- true only when the broker schedule surely says closed at this second of the server day. week_sessions: sessions
//--- read over the whole week; none means an unreadable schedule. An end not after its start is midnight
bool ScheduleClosed(const long second,const long &opened[],const long &ended[],const int week_sessions)
  {
   if(week_sessions<=0 || ArraySize(opened)!=ArraySize(ended))
      return false;
   for(int i=0; i<ArraySize(opened); i++)
     {
      long begin=opened[i]%DAY_SECONDS;
      long finish=ended[i]%DAY_SECONDS;
      if(finish<=begin)
         finish=DAY_SECONDS;
      if(second>=begin && second<finish)
         return false;
     }
   return true;
  }

class CLockMemory
  {
private:
   LockRecord        m_held;
   datetime          m_held_since;
   bool              m_acknowledged;
   bool              m_weaker;
   datetime          m_weaker_since;
   int               m_beats;
   long              m_last_beat;

   void              ForgetDrop()
     {
      m_weaker=false;
      m_weaker_since=0;
      m_beats=0;
      m_last_beat=-1;
     }

public:
                     CLockMemory()
     {
      ClearLock(m_held);
      m_held_since=0;
      m_acknowledged=false;
      ForgetDrop();
     }

   int               Level()
     {
      return m_held.level;
     }

   void              Held(LockRecord &lock)
     {
      lock=m_held;
     }

   void              Hold(const LockRecord &lock,const datetime now)
     {
      ForgetDrop();
      if(SameLock(lock,m_held))
         return;
      m_held=lock;
      m_held_since=now;
      m_acknowledged=false;
     }

   //--- the held lock is back on disk
   void              Rewritten()
     {
      ForgetDrop();
     }

   //--- readable=false: the file exists but says nothing sure, so the memory stands
   LOCK_STEP         Step(const bool readable,const LockRecord &found,const BeatRecord &beat,const datetime now)
     {
      //--- instants are rounded down: a strict comparison of seconds never takes an earlier beat for a later one
      if(beat.valid && beat.written>m_held_since && beat.level>=m_held.level && NamesLock(beat,m_held))
         m_acknowledged=true;
      if(!readable)
         return LOCK_KEPT;
      if(m_held.level==LEVEL_NONE || found.level>=m_held.level)
        {
         bool changed=!SameLock(found,m_held);
         Hold(found,now);
         if(changed)
            return LOCK_TAKEN;
         return LOCK_KEPT;
        }
      if(!m_acknowledged)
         return LOCK_REWRITE;
      if(!m_weaker)
        {
         m_weaker=true;
         m_weaker_since=now;
        }
      if(beat.valid && beat.written>m_weaker_since)
        {
         if(beat.level>found.level)
           {
            m_beats=0;
            m_last_beat=-1;
           }
         else if(beat.seq!=m_last_beat)
           {
            m_beats++;
            m_last_beat=beat.seq;
           }
        }
      if(m_beats>=CONFIRMING_BEATS)
        {
         Hold(found,now);
         return LOCK_DROPPED;
        }
      if(now-m_weaker_since>=REWRITE_AFTER_SECONDS)
         return LOCK_REWRITE;
      return LOCK_KEPT;
     }
  };

#endif
//+------------------------------------------------------------------+

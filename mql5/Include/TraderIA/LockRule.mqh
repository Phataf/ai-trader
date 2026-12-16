//+------------------------------------------------------------------+
//| TraderIA guardian - lock rule of mql5/README.md, as a pure       |
//| object: no file, no clock, no trading. Same behaviour as         |
//| FileGuardian in tests/guardian_support.py.                       |
//|                                                                  |
//| The guardian never lowers its lock alone. It drops one only if   |
//| the connector first published it (acknowledgement), then         |
//| confirmed the drop with two distinct later heartbeats.           |
//+------------------------------------------------------------------+
#ifndef TRADERIA_LOCKRULE_MQH
#define TRADERIA_LOCKRULE_MQH

#include <TraderIA/Protocol.mqh>

#define CONFIRMING_BEATS 2
#define REWRITE_AFTER_SECONDS 15   // H-GUARD-03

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
      if(m_held.level!=LEVEL_NONE && beat.valid && beat.written>m_held_since && beat.level>=m_held.level)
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

//+------------------------------------------------------------------+
//| TraderIA guardian - request quota of variant S (k = 0), as pure  |
//| functions: no file, no clock, no print, no trading. Same         |
//| behaviour as quota_start and quota_take in                       |
//| tests/guardian_quota_support.py.                                 |
//|                                                                  |
//| Outside a blackout: at most 9 requests in any sliding minute,    |
//| 0.15 per second, burst 1 (the guardian share of the account, D4).|
//| At each lease acquisition by a new instance, the quota journal   |
//| is resumed only if it is present, readable, of the same version  |
//| and account fingerprint, and the computer neither restarted nor  |
//| stepped its clock; otherwise the window gets 9 fictitious        |
//| requests at that instant: nothing at all leaves for 60 s.        |
//| Resumed intents carry the monotonic time they were written at:   |
//| a resume requires the same computer start, hence the same        |
//| monotonic clock. They are made 2 s younger, as a margin.         |
//+------------------------------------------------------------------+
#ifndef TRADERIA_QUOTARULE_MQH
#define TRADERIA_QUOTARULE_MQH

#define QUOTA_WINDOW_MS 60000
#define QUOTA_PER_MINUTE 9         // equal to TRADES_PER_MINUTE of Guardian.mq5 (checked by the source tests)
#define QUOTA_PER_SECOND 0.15      // equal to TRADES_PER_SECOND
#define QUOTA_BURST 1              // equal to TRADES_BURST
#define CLOCK_TOLERANCE_S 2
#define REJUVENATE_MS 2000         // CLOCK_TOLERANCE_S in milliseconds
#define RESTARTS_ALERT 3           // more starts than this in RESTARTS_WINDOW_S: GUARDIAN_RESTART_LOOP
#define RESTARTS_WINDOW_S 600

enum QUOTA_START
  {
   QUOTA_START_RESUMED,
   QUOTA_START_BLACKOUT
  };

//--- computer start estimated from the wall clock (s) and the monotonic clock (ms)
double QuotaBootS(const long tick_ms,const long utc_s)
  {
   return (double)utc_s-(double)tick_ms/1000.0;
  }

//--- two estimates of the computer start more than CLOCK_TOLERANCE_S apart: the wall clock stepped
bool QuotaClockStepped(const long before_tick_ms,const long before_utc_s,const long now_tick_ms,const long now_utc_s)
  {
   return MathAbs(QuotaBootS(now_tick_ms,now_utc_s)-QuotaBootS(before_tick_ms,before_utc_s))>CLOCK_TOLERANCE_S;
  }

//--- decision at a lease acquisition; reason: one of the six closed reasons, empty when resumed
QUOTA_START QuotaStart(const bool present,const bool readable,const bool same_account,const bool version_ok,
                       const long alive_tick_ms,const long alive_utc_s,const long now_tick_ms,const long now_utc_s,
                       const long &intent_tick_ms[],const long &intent_utc_s[],const long &start_utc_s[],
                       const long &start_tick_ms[],long &window_tick_ms[],string &reason)
  {
   reason="";
   //--- paired arrays of unequal length: the journal is unreadable, never truncated
   bool coherent=!(ArraySize(intent_tick_ms)!=ArraySize(intent_utc_s) ||
                   ArraySize(start_utc_s)!=ArraySize(start_tick_ms));
   for(int i=0; i<ArraySize(intent_tick_ms); i++)
      if(intent_tick_ms[i]<0 || intent_tick_ms[i]>alive_tick_ms)
         coherent=false;           // an intent after the beat that wrote it: not a journal of this rule
   for(int i=0; i<ArraySize(intent_utc_s); i++)
      if(intent_utc_s[i]<0)
         coherent=false;
   for(int i=0; i<ArraySize(start_utc_s); i++)
      if(start_utc_s[i]<0)
         coherent=false;
   for(int i=0; i<ArraySize(start_tick_ms); i++)
      if(start_tick_ms[i]<0)
         coherent=false;
   if(!present)
      reason="ABSENT";
   else
      if(!readable || !coherent)
         reason="UNREADABLE";
      else
         if(!version_ok)
            reason="VERSION";
         else
            if(!same_account)
               reason="OTHER_ACCOUNT";
            else
               if(now_tick_ms<alive_tick_ms)
                  reason="HOST_RESTART";   // the monotonic clock starts again from zero with the computer
               else
                  if(QuotaClockStepped(alive_tick_ms,alive_utc_s,now_tick_ms,now_utc_s))
                     reason="CLOCK_STEP";  // or a restarted computer already up longer: the same blackout
   if(reason!="")
     {
      ArrayResize(window_tick_ms,QUOTA_PER_MINUTE);
      for(int i=0; i<QUOTA_PER_MINUTE; i++)
         window_tick_ms[i]=now_tick_ms;
      return QUOTA_START_BLACKOUT;
     }
   ArrayResize(window_tick_ms,0);
   for(int i=0; i<ArraySize(intent_tick_ms); i++)
     {
      long younger=intent_tick_ms[i]+REJUVENATE_MS;
      if(now_tick_ms-younger<QUOTA_WINDOW_MS)
        {
         int count=ArraySize(window_tick_ms);
         ArrayResize(window_tick_ms,count+1);
         window_tick_ms[count]=younger;
        }
     }
   ArraySort(window_tick_ms);
   return QUOTA_START_RESUMED;
  }

//--- one token of the bucket and one place in the sliding minute, or nothing; touches only its arguments
bool QuotaTake(const long now_tick_ms,double &tokens,long &tokens_tick,long &window_tick_ms[])
  {
   long elapsed=now_tick_ms-tokens_tick;
   if(elapsed<0)
      elapsed=0;
   tokens=MathMin((double)QUOTA_BURST,tokens+(double)elapsed/1000.0*QUOTA_PER_SECOND);
   if(now_tick_ms>tokens_tick)
      tokens_tick=now_tick_ms;
   int kept=0;
   for(int i=0; i<ArraySize(window_tick_ms); i++)
      if(now_tick_ms-window_tick_ms[i]<QUOTA_WINDOW_MS)
        {
         window_tick_ms[kept]=window_tick_ms[i];
         kept++;
        }
   ArrayResize(window_tick_ms,kept);
   if(tokens<1.0 || kept>=QUOTA_PER_MINUTE)
      return false;
   tokens-=1.0;
   ArrayResize(window_tick_ms,kept+1);
   window_tick_ms[kept]=now_tick_ms;
   return true;
  }

#endif
//+------------------------------------------------------------------+

//+------------------------------------------------------------------+
//| TraderIA guardian - exclusivity lease of mql5/README.md, as pure |
//| functions: no terminal variable, no clock, no trading. Same      |
//| behaviour as lease_action in tests/guardian_lease_support.py.    |
//|                                                                  |
//| One guardian per effective account identity (owner decision      |
//| E4, prerequisite P2). The lease is one terminal global variable  |
//| whose value packs the holder token and the expiry:               |
//| token*2^32+expiry, in seconds since the computer started; 0 when |
//| free. The guardian changes it only by compare-and-set            |
//| (Guardian.mq5, ClaimLease).                                      |
//+------------------------------------------------------------------+
#ifndef TRADERIA_LEASERULE_MQH
#define TRADERIA_LEASERULE_MQH

#define LEASE_SECONDS 10           // a holder silent this long can be replaced (H-GUARD-07)
#define LEASE_TOKEN_LIMIT 1048576  // 2^20 tokens per account identity and terminal session
#define LEASE_EXPIRY_SPAN 4294967296 // 2^32 seconds: token*span+expiry stays below 2^52, exact in a double

enum LEASE_STATE
  {
   LEASE_WAITING,                  // holds nothing: may take a free or expired lease
   LEASE_OWNER,                    // holds the lease: the only guardian of this account that acts
   LEASE_LOST                      // held it and lost it: for good, it never fights back
  };

enum LEASE_ACTION
  {
   LEASE_ACQUIRE,                  // compare-and-set from the word read to a new own word
   LEASE_RENEW,                    // the same, from its own word, still untouched
   LEASE_REFUSE,                   // another guardian holds it: alert, send nothing
   LEASE_LOSE,                     // its word was replaced: no request, no write, for good
   LEASE_STAY_LOST
  };

long LeaseWord(const long token,const long expiry)
  {
   return token*LEASE_EXPIRY_SPAN+expiry;
  }

long LeaseToken(const long word)
  {
   return word/LEASE_EXPIRY_SPAN;
  }

long LeaseExpiry(const long word)
  {
   return word%LEASE_EXPIRY_SPAN;
  }

//--- 0 is a free lease; any other value this rule does not write is held by an unknown guardian
bool LeaseValid(const long word)
  {
   return word>0 && LeaseToken(word)>=1 && LeaseToken(word)<LEASE_TOKEN_LIMIT;
  }

//--- token: its own token; held: the last word it wrote; found: the word read now (-1: not a word of this rule)
LEASE_ACTION LeaseAction(const LEASE_STATE state,const long token,const long held,const long found,const long now)
  {
   if(state==LEASE_LOST)
      return LEASE_STAY_LOST;
   if(state==LEASE_OWNER)
     {
      if(found==held)
         return LEASE_RENEW;       // even late: nobody took it, the token is still its own
      return LEASE_LOSE;
     }
   if(found==0)
      return LEASE_ACQUIRE;
   if(!LeaseValid(found))
      return LEASE_REFUSE;         // never taken over: a value of unknown origin
   if(LeaseExpiry(found)<=now || LeaseToken(found)==token)
      return LEASE_ACQUIRE;
   return LEASE_REFUSE;
  }

#endif
//+------------------------------------------------------------------+

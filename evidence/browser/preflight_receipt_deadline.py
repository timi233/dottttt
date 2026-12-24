"""Observe a complete rendered-DOM rejection from the actual keyboard event.

The 5s product gate does not include the test client's polling/transport
latency. Read the frozen browser-monotonic measurement with a bounded grace;
a genuinely late UI still fails the unchanged limit.
"""
from math import isfinite
from time import monotonic, sleep

LIMIT_MS = 5000
READ_TIMEOUT_MS = 7000
WITNESS = r"""([text, error]) => {
  const prompt=document.querySelector('#prompt'), notice=document.querySelector('#proposalNotice');
  const help=document.querySelector('#proposalHelp'), history=document.querySelector('#messages');
  const send=document.querySelector('#send'), chat=document.querySelector('#chat');
  const witness={start:null, elapsed:null};
  window.__rejectedPreflight=witness;
  function receiveKey(event){
    if(event.isTrusted && event.target===prompt && event.ctrlKey && event.key==='Enter' && witness.start===null)
      witness.start=performance.now();
  }
  function ready(){
    if(witness.start!==null && witness.elapsed===null &&
       notice.textContent.includes(error) && !help.hidden && !send.disabled &&
       prompt.value===text && !history.querySelector('.bubble') &&
       history.textContent==='会话已就绪。发送第一条消息即可开始。'){
      witness.elapsed=performance.now()-witness.start;
      observer.disconnect();
      document.removeEventListener('keydown',receiveKey,true);
      Object.freeze(witness);
    }
  }
  const observer=new MutationObserver(ready);
  observer.observe(chat,{subtree:true,childList:true,attributes:true,characterData:true});
  document.addEventListener('keydown',receiveKey,true);
}"""


# A direct function expression for the existing browser evaluation channel.
# Do not pass a string predicate to wait_for_function: its in-page eval is
# forbidden by the application's unchanged script-src CSP.
READ_FROZEN_WITNESS = """() => {
  const w=window.__rejectedPreflight;
  return w && Object.isFrozen(w) && Number.isFinite(w.elapsed) && w.elapsed>=0 ? w.elapsed : null;
}"""


def read_frozen_witness(read):
    """Poll only the frozen measurement. Never accept a late read response."""
    deadline = monotonic() + READ_TIMEOUT_MS / 1000
    while monotonic() < deadline:
        elapsed = read()
        remaining = deadline - monotonic()
        if remaining < 0:
            break
        if elapsed is not None:
            if type(elapsed) not in (int, float) or not isfinite(elapsed) or elapsed < 0:
                raise AssertionError("invalid frozen preflight measurement")
            return elapsed
        if remaining <= 0:
            break
        sleep(min(.025, remaining))
    raise AssertionError("frozen preflight measurement was not readable within 7000ms")

"""Read-only validation of actual Pi JSON-mode tool events and retained pilot journal."""
from nrg_control.local_lead import TOOLS, require
from nrg_control.role_dispatch import parse_usage
import json


def verify_trace(raw, result, registry, config_sha):
    require(registry=={'active':sorted(TOOLS),'config_sha256':config_sha},'actual active tool inventory mismatch')
    events=[]
    settled=False
    for line in raw.splitlines():
        try: d=json.loads(line)
        except ValueError: continue
        if not isinstance(d,dict): continue
        if d.get('type')=='tool_execution_start':
            name=d.get('toolName'); require(name in TOOLS,'unexpected actual Pi tool: '+str(name))
            if name!='nrg_local_status': events.append((name,d.get('args')))
        if d.get('type')=='agent_settled': settled=not d.get('aborted',False)
    expected=[('nrg_local_'+r['intent']['action'],r['intent']['args']) for r in result['records']]
    require(events==expected and settled,'actual Pi calls do not match durable journal or agent did not settle')
    usage=parse_usage(raw)['usage']; total=usage['totalTokens']
    require(type(total) is int and 0<total<=1_000_000 and usage['responses']>0,'lead resource policy exceeded or usage absent')
    return {'actual_tool_calls':len(events),'settled':settled,'usage':usage}

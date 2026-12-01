/** Explicitly loaded isolated OC5 pilot tools. No generic command interface. */
import { Type } from 'typebox';
import { execFile } from 'node:child_process';
import { writeFileSync } from 'node:fs';

const names = ['nrg_continue_status','nrg_continue_develop','nrg_continue_finish'];
const config = process.env.NRG_OC5B_CONFIG;
const pin = process.env.NRG_OC5B_CONFIG_SHA256;
const python = process.env.NRG_OC5B_PYTHON;
const registry = process.env.NRG_OC5B_REGISTRY;
const cwd = process.env.NRG_OC5B_CONTROLLER;
// The broker enforces the same UTF-8 limits. maxLength is only a coarse
// schema guard; the byte checks below are authoritative for Unicode.
const limits = {rationale:4096,review_reconciliation:4096,conclusion:8192,next_action:4096};
const s = (field) => Type.String({minLength:1,maxLength:limits[field],description:`Nonempty text, at most ${limits[field]} UTF-8 bytes`});
export default function(pi) {
  if (![config,pin,python,registry,cwd].every(x=>typeof x==='string' && x.length)) throw Error('missing host pilot configuration');
  if (!/^[0-9a-f]{64}$/.test(pin)) throw Error('invalid config pin');
  let ready = false;
  let failed = false;
  pi.on('session_start', () => {
    const active = [...pi.getActiveTools()].sort();
    const expected = [...names].sort();
    if (JSON.stringify(active)!==JSON.stringify(expected)) throw Error('unexpected active tool set');
    writeFileSync(registry,JSON.stringify({active,config_sha256:pin})+'\n',{flag:'wx',mode:0o400});
    ready = true;
  });
  function tool(name,description,parameters,action) {
    pi.registerTool({name,label:name,description,parameters,
      async execute(_id,params,signal) {
        if (!ready || JSON.stringify([...pi.getActiveTools()].sort())!==JSON.stringify([...names].sort())) throw Error('tool registry not verified');
        if (failed) throw Error('prior tool failure; no retry or further mutation');
        const arg = JSON.stringify(params);
        if (Buffer.byteLength(arg)>32768 || Object.entries(limits).some(([field,limit])=>field in params && Buffer.byteLength(params[field],'utf8')>limit)) {
          failed=true;
          throw Error('tool arguments exceed UTF-8 byte limit; STOP');
        }
        return await new Promise(resolve=>execFile(python,['-m','nrg_control.local_continuation','--config',config,'--config-sha256',pin,action,arg],
          {cwd,timeout:action==='develop'?720000:30000,maxBuffer:131072,signal,windowsHide:true},(error,stdout)=>{
            if (error) failed=true;
            const out=stdout.trim() || JSON.stringify({ok:false,error:'local broker failed; inspect retained evidence, do not retry'});
            resolve({content:[{type:'text',text:out}],details:{ok:!error},isError:!!error});
          }));
      }});
  }
  tool(names[0],'Read the accepted OC5A conclusion, exact capability request and full independent review. Inspect authority.',Type.Object({},{additionalProperties:false}),'status');
  tool(names[1],'Submit one bounded local Development mission using the exact retained capability hash. No release activation. Reconcile the independent review explicitly.',Type.Object({capability_sha256:Type.String({pattern:'^[0-9a-f]{64}$'}),rationale:s('rationale'),review_reconciliation:s('review_reconciliation')},{additionalProperties:false}),'develop');
  tool(names[2],'Record bounded conclusion and next action at the promotion boundary, or HOLD without implementation.',Type.Object({conclusion:s('conclusion'),next_action:s('next_action')},{additionalProperties:false}),'finish');
}

/** Explicitly loaded isolated OC5 pilot tools. No generic command interface. */
import { Type } from 'typebox';
import { execFile } from 'node:child_process';
import { writeFileSync } from 'node:fs';

const names = ['nrg_local_status','nrg_local_plan','nrg_local_probe','nrg_local_capability','nrg_local_review','nrg_local_finish'];
const config = process.env.NRG_OC5_CONFIG;
const pin = process.env.NRG_OC5_CONFIG_SHA256;
const python = process.env.NRG_OC5_PYTHON;
const registry = process.env.NRG_OC5_REGISTRY;
const cwd = process.env.NRG_OC5_CONTROLLER;
const s = (maxLength) => Type.String({minLength:1,maxLength});
export default function(pi) {
  if (![config,pin,python,registry,cwd].every(x=>typeof x==='string' && x.length)) throw Error('missing host pilot configuration');
  if (!/^[0-9a-f]{64}$/.test(pin)) throw Error('invalid config pin');
  let ready = false;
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
        const arg = JSON.stringify(params);
        if (Buffer.byteLength(arg)>8192) throw Error('tool args too large');
        return await new Promise(resolve=>execFile(python,['-m','nrg_control.local_lead','--config',config,'--config-sha256',pin,action,arg],
          {cwd,timeout:action==='review'?150000:135000,maxBuffer:262144,signal,windowsHide:true},(error,stdout)=>{
            const out=stdout.trim() || JSON.stringify({ok:false,error:'local broker failed; inspect retained evidence, do not retry'});
            resolve({content:[{type:'text',text:out}],details:{ok:!error},isError:!!error});
          }));
      }});
  }
  tool(names[0],'Inspect retained research state and current authority; does not execute experiments.',Type.Object({},{additionalProperties:false}),'status');
  tool(names[1],'Record one scientific fixture hypothesis, method and acceptance criteria before any probe.',Type.Object({hypothesis:s(1200),method:s(1200),acceptance:s(1200)},{additionalProperties:false}),'plan');
  tool(names[2],'Run one local pure fixture probe. Choose value 0..96. For the second probe give distinct input and a prospective predicted output based on first observation.',Type.Object({value:Type.Integer({minimum:0,maximum:96}),prediction:Type.Union([Type.Integer({minimum:0,maximum:96}),Type.Null()]),rationale:s(600)},{additionalProperties:false}),'probe');
  tool(names[3],'Request unavailable exhaustive-check fixture capability; does not execute it or launch Development.',Type.Object({question:s(1200),acceptance:s(1200),wall_s:Type.Integer({minimum:1,maximum:60}),bytes:Type.Integer({minimum:1,maximum:1048576})},{additionalProperties:false}),'capability');
  tool(names[4],'Delegate independent read-only assessment to existing nrg-scientist role once, using retained evidence.',Type.Object({},{additionalProperties:false}),'review');
  tool(names[5],'Record bounded conclusion and next action at the Development authority boundary.',Type.Object({conclusion:s(1800),next_action:s(1000)},{additionalProperties:false}),'finish');
}

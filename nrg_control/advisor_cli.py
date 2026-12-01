"""Trusted host entry for optional advisor records; never an execution grant."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
from . import advisor as a, pr_authority as auth
from .offline_env import read_regular


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True)
    sub=p.add_subparsers(dest='operation',required=True)
    record=sub.add_parser('record');record.add_argument('--input',type=Path,required=True)
    exchange=sub.add_parser('exchange');exchange.add_argument('--checkpoint',required=True)
    exchange.add_argument('--publish',action='store_true');exchange.add_argument('--receive',action='store_true')
    auth.add_identity_args(exchange);exchange.add_argument('--auth-fd',type=int)
    reconcile=sub.add_parser('reconcile');reconcile.add_argument('--checkpoint',required=True);reconcile.add_argument('--source-sha256',required=True)
    reconcile.add_argument('--decision',choices=['accepted','rejected','deferred'],required=True);reconcile.add_argument('--rationale-file',type=Path,required=True)
    args=p.parse_args(argv);s=a.AdvisorStore(args.root)
    if args.operation=='record':result=s.save_checkpoint(auth._strict_json(read_regular(args.input,a.MAX_DOC)))
    elif args.operation=='reconcile':result=s.reconcile(args.checkpoint,args.source_sha256,args.decision,read_regular(args.rationale_file,a.MAX_TEXT).decode('utf-8'))
    else:
        if args.publish or args.receive:
            auth.configure_from_args(args)
            if args.auth_fd is None:p.error('remote exchange requires a locally inherited read-only credential FD')
            with os.fdopen(args.auth_fd,'rb') as f:raw=f.read(1025)
            if len(raw)>1024:p.error('credential input exceeds cap')
            client=auth.GitHubReadClient(raw.decode('ascii').rstrip('\r\n'),timeout=10);del raw
            sync=a.AdvisorSync.live(s,s.root/'transport',client,publish=args.publish,receive=args.receive)
        else:sync=a.AdvisorSync(s)
        result={'publication':sync.flush(args.checkpoint),'advice':sync.poll(args.checkpoint),'authority':'none'}
    print(json.dumps(result,sort_keys=True,ensure_ascii=False));return 0


if __name__=='__main__':raise SystemExit(main())

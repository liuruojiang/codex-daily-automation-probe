"""Verify the reviewed dated package with the pinned E1 daily reader before publication."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from member_checkpoint_policy import DEC10_FORMAL_READ_POLICY, validate_checkpoint_directory
from microcap_recovery_handoff import DEC10_FORMAL_PRODUCER, RETURN_GUARD_RUNTIME


def verify(reader, checkpoint, runtime_config):
    reader,checkpoint=Path(reader).resolve(),Path(checkpoint).resolve()
    config=json.loads(Path(runtime_config).read_bytes())
    actual=subprocess.check_output(['git','-C',str(reader),'rev-parse','HEAD'],encoding='utf-8').strip()
    if (actual!=RETURN_GUARD_RUNTIME or config.get('schema')!='member_daily_runtime_v1'
            or (config.get('strategy_sha'),config.get('core_strategy_sha'))!=(actual,actual)
            or json.loads(checkpoint.read_bytes()).get('strategy_sha')!=DEC10_FORMAL_PRODUCER):
        raise ValueError('Dated recovery needs the exact existing E1 daily checkout and configuration')
    validate_checkpoint_directory(checkpoint,DEC10_FORMAL_READ_POLICY)
    sys.path.insert(0,str(reader))
    from scripts import member_daily_signal as daily, member_period_handoff as handoff
    if any(not Path(module.__file__).resolve().is_relative_to(reader) for module in (daily,handoff)):
        raise ValueError('Member bridge modules escaped the exact reader checkout')
    handoff.verify(checkpoint)
    document,_,_,_,history,turnover,saved=daily.load_checkpoint(checkpoint)
    versions=saved['versions']
    if set(versions)!=set(daily.VERSIONS):
        raise ValueError('Dated recovery requires all three E1 native model states')
    for version,module in daily.native_modules().items():
        calculated,_=daily.calculate_native(version,module,history,turnover)
        actual_state=calculated.iloc[0]
        if any(str(actual_state[key])!=str(versions[version][key])
               for key in ('strategy_revision','current_holding','next_holding')):
            raise ValueError('E1 reader native model state differs for '+version)
    return dict(status='exact_e1_reader_verified',reader_sha=actual,producer_sha=DEC10_FORMAL_PRODUCER,
                session=document['as_of_date'],checkpoint_sha256=sha256(checkpoint.read_bytes()).hexdigest(),
                versions=list(daily.VERSIONS))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('reader','checkpoint','runtime-config'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(verify(args.reader,args.checkpoint,args.runtime_config)))

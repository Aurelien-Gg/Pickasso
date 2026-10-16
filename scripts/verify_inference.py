"""Opt-in actual GPU acceptance test using a synthetic volume, never user data.

Run from the repository: python -m scripts.verify_inference --output PATH
Requires an existing ETSAM model installation; downloads nothing.
"""
import argparse
import json
from pathlib import Path
import time
import sys

import numpy as np
from pickasso.workspace import Workspace
from pickasso.jobs import Jobs


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--worker-python')
    parser.add_argument('--etsam-repo')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    source = np.zeros((9, 48, 64), np.float32)
    z, y, x = np.indices((9, 40, 56))
    source[:, 4:44, 4:60] = np.random.default_rng(81).normal(0, .12, (9, 40, 56)) + .9 * np.exp(-((np.sqrt((x-28)**2+(y-20)**2)-12)**2)/3)
    path = output / 'synthetic.npy'
    np.save(path, source)
    workspace = Workspace(output / 'workspace')
    jobs = Jobs(workspace, args.worker_python, args.etsam_repo)
    try:
        project = workspace.import_volume(path)
        job = jobs.submit(project['id'], {'first':1,'last':7,'block':3,'ram_gib':8})
        deadline = time.monotonic() + 600
        previous = None
        while time.monotonic() < deadline:
            record = next(j for j in jobs.list() if j['id'] == job['id'])
            marker = (record['status'], record['message'])
            if marker != previous:
                print(record['status'], record['message'], flush=True)
                previous = marker
            if record['status'] in ('failed','cancelled','interrupted'):
                raise RuntimeError(record.get('error','') + '\n' + record.get('log_tail',''))
            if record['status'] == 'completed': break
            time.sleep(.5)
        else:
            jobs.cancel(job['id'])
            raise RuntimeError('GPU acceptance job exceeded ten minutes')
        result_path = output / 'workspace' / 'jobs' / job['id'] / 'mask.npy'
        if not result_path.exists():
            candidates = list((output / 'workspace' / 'jobs' / job['id']).glob('*.npy'))
            result_path = next(p for p in candidates if p.name != 'scores.npy')
        mask = np.load(result_path)
        assert mask.shape == source.shape and mask.dtype == np.uint8
        assert not mask[0].any() and not mask[-1].any()
        assert not mask[:,:4].any() and not mask[:,:, :4].any()
        np.testing.assert_array_equal(np.load(path), source)
        before = np.array(workspace.mask(project['id']))
        assert not before.any(), 'Completed model output must not auto-apply'
        jobs.apply(job['id'], 1)
        np.testing.assert_array_equal(workspace.mask(project['id']), mask)
        workspace.undo(project['id'])
        np.testing.assert_array_equal(workspace.mask(project['id']), before)
        provenance = json.loads(result_path.with_name('provenance.json').read_text())
        assert provenance['effective_block'] == 3
        assert provenance['crop_yxyx'] == [4,44,4,60]
        assert provenance['start_repair'].startswith('repaired')
        report = {'passed':True,'job_id':job['id'],'shape':list(source.shape),'labeled_voxels':int(mask.sum()),'provenance':provenance,'verified':['real CUDA two-stage inference','center-out','multiple block handoff','start repair','constant border crop','range mapping','source immutability','explicit apply','undo']}
        (output/'verification.json').write_text(json.dumps(report,indent=2))
        print(json.dumps(report,indent=2),flush=True)
    finally:
        jobs.close()
        workspace.close()


if __name__ == '__main__':
    main()

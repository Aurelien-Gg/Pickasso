import subprocess
import sys
from pickasso.locking import WorkspaceLock


def test_workspace_writer_lock_is_exclusive_and_released(tmp_path):
    script = 'from pickasso.locking import WorkspaceLock; import sys; lock=WorkspaceLock(sys.argv[1]); print("acquired"); lock.close()'
    with WorkspaceLock(tmp_path):
        result = subprocess.run([sys.executable, '-c', script, str(tmp_path)], capture_output=True, text=True)
        assert result.returncode != 0
        assert 'already open' in result.stderr
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0 and 'acquired' in result.stdout


def test_crashed_writer_releases_os_lock(tmp_path):
    script = 'from pickasso.locking import WorkspaceLock; import os,sys; lock=WorkspaceLock(sys.argv[1]); os._exit(0)'
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)])
    assert result.returncode == 0
    with WorkspaceLock(tmp_path):
        assert (tmp_path / '.pickasso.lock').is_file()

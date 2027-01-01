import os


def _flag(jobs_dir, job_id):
    return os.path.join(jobs_dir, f'{job_id}.cancel')


def is_cancelled(jobs_dir, job_id):
    return os.path.exists(_flag(jobs_dir, job_id))


def clear_cancel(jobs_dir, job_id):
    try:
        os.remove(_flag(jobs_dir, job_id))
    except FileNotFoundError:
        pass


def orphan_flags(jobs_dir):
    """回傳沒有對應 job JSON 的取消旗標（工作已刪除或已結束）的 job_id。"""
    ids = []
    for name in os.listdir(jobs_dir):
        if name.endswith('.cancel'):
            job_id = name[:-len('.cancel')]
            if not os.path.exists(os.path.join(jobs_dir, f'{job_id}.json')):
                ids.append(job_id)
    return ids

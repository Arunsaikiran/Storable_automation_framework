# CHANGE: YAML generation (23/11/2026). Shared YAML storage on S3, so every laptop and CI runner uses the same config/ YAML.
# Turned on by an 's3:' block in creds/<environment>.yaml (bucket, prefix, profile, aws_region). With no block nothing changes.
# main.py calls pull() before the YAML is read and push() after YAML generation. The validators still read local files.
# For each file: same content (md5) -> nothing; different -> the newer copy wins (pull downloads, push uploads).
# Nothing is ever deleted, on either side.
# CHANGE: S3 storage (01/12/2026). The master workbooks (yaml_generation/master_files/) are synced the same way, under
# master_prefix. upload_run() writes each run's output folder, the YAML and workbook it read, and run_manifest.json to
# output_prefix (off when output_prefix is blank). Every upload is encrypted (SSE-S3, or SSE-KMS when kms_key_id is set).
import hashlib
import json
import os

import yaml


def _settings(base_dir, env):
    with open(os.path.join(base_dir, "creds", f"{env}.yaml")) as f:
        s3 = (yaml.safe_load(f) or {}).get("s3")
    if not s3:
        return None
    if not s3.get("bucket"):
        raise ValueError(f"creds/{env}.yaml: the s3 block has no bucket")
    return s3


def _client(s3):
    import boto3
    return boto3.Session(profile_name=s3.get("profile") or None,
                         region_name=s3.get("aws_region") or None).client("s3")


def _prefix(s3):
    return (s3.get("prefix") or "config").strip("/")


def _folders(base_dir, s3):
    """(local folder, S3 prefix) pairs kept in sync: the config/ YAML and the master workbooks."""
    return [(os.path.join(base_dir, "config"), _prefix(s3)),
            (os.path.join(base_dir, "yaml_generation", "master_files"), (s3.get("master_prefix") or "master_files").strip("/"))]


def _upload_args(s3):
    """Server-side encryption on every object: SSE-KMS with kms_key_id, otherwise SSE-S3."""
    if s3.get("kms_key_id"):
        return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": s3["kms_key_id"]}
    return {"ServerSideEncryption": "AES256"}


def _skip(name):
    # Excel's lock file (~$name.xlsx) while a workbook is open: never synced.
    return name.startswith("~$")


def _inside(folder, rel):
    """Local path for an S3 key; refuses a key that would land outside the folder (e.g. '../creds/dev.yaml')."""
    root = os.path.realpath(folder)
    path = os.path.realpath(os.path.join(root, *rel.split("/")))
    if os.path.commonpath([root, path]) != root:
        raise ValueError(f"S3 key '{rel}' points outside {folder}, not downloaded")
    return path


def _md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def _local(folder):
    files = {}
    for root, _, names in os.walk(folder):
        for name in names:
            if _skip(name):
                continue
            path = os.path.join(root, name)
            files[os.path.relpath(path, folder).replace(os.sep, "/")] = (_md5(path), os.path.getmtime(path))
    return files


def _remote(client, bucket, prefix):
    files = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(prefix) + 1:]
            if rel and not rel.endswith("/") and not _skip(rel.rsplit("/", 1)[-1]):
                # ETag is the md5 for a single-part upload (YAML and workbooks are far below the 8 MB multipart size).
                files[rel] = (obj["ETag"].strip('"'), obj["LastModified"].timestamp())
    return files


def plan(local, remote):
    """(to download, to upload): files missing on one side, or different and newer on the other side."""
    # ponytail: newest-wins on timestamps (laptop clock vs S3 clock). Two people editing one file: the later one wins and
    # the earlier is kept as an older version in the bucket (versioning on). Add locking or review if that becomes common.
    down = [rel for rel, (md5, at) in remote.items()
            if rel not in local or (local[rel][0] != md5 and at > local[rel][1])]
    up = [rel for rel, (md5, at) in local.items()
          if rel not in remote or (remote[rel][0] != md5 and at > remote[rel][1])]
    return sorted(down), sorted(up)


def pull(base_dir, env, log):
    """Download newer YAML and master workbooks from S3. Raises on any S3 error, so the run does not use an old copy."""
    s3 = _settings(base_dir, env)
    if s3 is None:
        log.info("S3 storage: off (no s3 block in creds/%s.yaml), using local config/ and master_files/", env)
        return
    client, bucket = _client(s3), s3["bucket"]
    for folder, prefix in _folders(base_dir, s3):
        remote = _remote(client, bucket, prefix)
        down, _ = plan(_local(folder), remote)
        for rel in down:
            path = _inside(folder, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            client.download_file(bucket, f"{prefix}/{rel}", path)
            # The file gets the S3 time, so it is not seen as a local edit and uploaded back.
            os.utime(path, (remote[rel][1], remote[rel][1]))
        log.info("S3 storage: %d file(s) downloaded from s3://%s/%s/", len(down), bucket, prefix)


def push(base_dir, env, log):
    """Upload new or locally changed YAML and master workbooks to S3. Raises on any S3 error."""
    s3 = _settings(base_dir, env)
    if s3 is None:
        return
    client, bucket, extra = _client(s3), s3["bucket"], _upload_args(s3)
    for folder, prefix in _folders(base_dir, s3):
        _, up = plan(_local(folder), _remote(client, bucket, prefix))
        for rel in up:
            client.upload_file(os.path.join(folder, *rel.split("/")), bucket, f"{prefix}/{rel}", ExtraArgs=extra)
        log.info("S3 storage: %d file(s) uploaded to s3://%s/%s/%s", len(up), bucket, prefix,
                 ("  " + ", ".join(up)) if up else "")


def run_key(output_prefix, env, run_dir, output_dir, run_date):
    """<output_prefix>/<env>/<layer>[/<report_pack>]/<YYYY-MM-DD>/validation_<run_id>"""
    parent = os.path.relpath(os.path.dirname(run_dir), output_dir).replace(os.sep, "/")
    return "/".join([output_prefix.strip("/"), env, parent, run_date, os.path.basename(run_dir)])


def upload_run(base_dir, env, log, run_dir, used, manifest):
    """Upload the run folder, the files it read (used: {published path: local path}) and run_manifest.json.
    Write-once: the run_id makes every key new, and nothing is overwritten or deleted. Raises on any S3 error."""
    s3 = _settings(base_dir, env)
    if s3 is None or not s3.get("output_prefix"):
        return
    with open(os.path.join(run_dir, "run_manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    files = {}
    for root, _, names in os.walk(run_dir):
        for name in names:
            path = os.path.join(root, name)
            files[os.path.relpath(path, run_dir).replace(os.sep, "/")] = path
    files.update(used)
    client, bucket, extra = _client(s3), s3["bucket"], _upload_args(s3)
    key = run_key(s3["output_prefix"], env, run_dir, os.path.join(base_dir, "output"), manifest["started_at"][:10])
    for rel, path in sorted(files.items()):
        client.upload_file(path, bucket, f"{key}/{rel}", ExtraArgs=extra)
    log.info("S3 storage: run uploaded to s3://%s/%s/ (%d file(s))", bucket, key, len(files))


if __name__ == "__main__":
    same, old, new = ("a", 100.0), ("b", 100.0), ("c", 200.0)
    assert plan({"x": same}, {"x": same}) == ([], [])                  # same content: nothing
    assert plan({}, {"x": same}) == (["x"], [])                         # only on S3: download
    assert plan({"x": same}, {}) == ([], ["x"])                         # only local: upload
    assert plan({"x": old}, {"x": new}) == (["x"], [])                  # S3 newer: download
    assert plan({"x": new}, {"x": old}) == ([], ["x"])                  # local newer: upload
    assert _skip("~$bronze_postgres_edge_master.xlsx") and not _skip("units.yaml")
    assert _upload_args({}) == {"ServerSideEncryption": "AES256"}
    assert _upload_args({"kms_key_id": "k"})["ServerSideEncryption"] == "aws:kms"
    here = os.path.abspath("config")
    assert _inside(here, "historical/x/units.yaml").startswith(os.path.realpath(here))
    try:
        _inside(here, "../creds/dev.yaml")
        raise AssertionError("path outside the folder was accepted")
    except ValueError:
        pass
    out = os.path.join("base", "output")
    assert run_key("/output/", "dev", os.path.join(out, "bronze_postgres_edge", "validation_1"), out, "2026-12-01") \
        == "output/dev/bronze_postgres_edge/2026-12-01/validation_1"
    print("s3_yaml_store self-check: ok")

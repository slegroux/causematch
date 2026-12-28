"""entrypoint.sh, the image's start: plain uvicorn, or uvicorn under Litestream when
LITESTREAM_BUCKET is set. Run for real with fake litestream and uvicorn on PATH that log
their arguments, one per line, and the LITESTREAM_DB they were given. And
scripts/deploy_production.sh's and deploy_preview.sh's refusals, with a fake gcloud: no real one ever runs."""

import json
import os
import shlex
import shutil
import subprocess

import pytest
from conftest import ROOT

FAKE = """#!/bin/sh
{ echo "== $(basename "$0") LITESTREAM_DB=${LITESTREAM_DB:-}"; printf '%s\\n' "$@"; } >> "$LOG"
"""


def start(tmp_path, **env):
    """Run entrypoint.sh; (returncode, stderr, [[program, arg, ...], ...] as called)."""
    bin_dir, log = tmp_path / "bin", tmp_path / "calls.log"
    bin_dir.mkdir(exist_ok=True)
    for name in ("litestream", "uvicorn"):
        (bin_dir / name).write_text(FAKE)
        (bin_dir / name).chmod(0o755)
    log.write_text("")
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "LOG": str(log), "PORT": "8080"}
    r = subprocess.run(
        ["sh", str(ROOT / "entrypoint.sh")],
        check=False,
        env=base | {"CAUSEMATCH_DB": str(tmp_path / "causematch.db")} | env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    calls = [c.strip().split("\n") for c in log.read_text().split("== ") if c.strip()]
    return r.returncode, r.stderr, calls


def procfile_uvicorn():
    """The Procfile's command, as entrypoint.sh must run it: no uv run, PORT=8080."""
    line = (ROOT / "Procfile").read_text().strip().removeprefix("web: uv run ")
    return shlex.split(line.replace("${PORT:-8080}", "8080"))


def test_without_a_bucket_it_runs_the_procfiles_uvicorn_and_refuses_cloud_run_production(
    tmp_path,
):
    rc, _, calls = start(
        tmp_path, CAUSEMATCH_ENV="preview", K_SERVICE="causematch-preview"
    )
    assert rc == 0
    assert calls == [["uvicorn LITESTREAM_DB=", *procfile_uvicorn()[1:]]]

    # production on Cloud Run would keep its only database in the container
    for env in ({"CAUSEMATCH_ENV": "production"}, {}):
        rc, err, calls = start(tmp_path, K_SERVICE="causematch", **env)
        assert rc == 1 and "LITESTREAM_BUCKET" in err and calls == []


def test_with_a_bucket_it_restores_a_missing_database_then_replicates_under_uvicorn(
    tmp_path,
):
    db, config = str(tmp_path / "causematch.db"), str(ROOT / "litestream.yml")
    env = {"CAUSEMATCH_ENV": "production", "K_SERVICE": "causematch"}
    rc, _, calls = start(tmp_path, LITESTREAM_BUCKET="b", **env)
    assert rc == 0
    replicate = [
        f"litestream LITESTREAM_DB={db}",
        "replicate",
        "-config",
        config,
        "-exec",
        " ".join(procfile_uvicorn()),
    ]
    assert calls == [
        [f"litestream LITESTREAM_DB={db}", "restore", "-config", config]
        + ["-if-replica-exists", db],
        replicate,
    ]

    # the file is there already (a restart within the instance): no restore over it
    open(db, "w").close()
    rc, _, calls = start(tmp_path, LITESTREAM_BUCKET="b", **env)
    assert rc == 0 and calls == [replicate]
    assert os.path.getsize(db) == 0


def test_a_preview_with_a_bucket_never_starts(tmp_path):
    """Production switched to CAUSEMATCH_ENV=preview keeps its bucket: its admin's "Reset
    demo data" would wipe the database and Litestream replicate the wipe."""
    for env in ({"K_SERVICE": "causematch"}, {}):
        rc, err, calls = start(
            tmp_path, CAUSEMATCH_ENV="preview", LITESTREAM_BUCKET="b", **env
        )
        assert rc == 1 and "a preview never replicates" in err and calls == []


def test_the_images_start_is_entrypoint_sh():
    """The Dockerfile's last CMD is what Cloud Run runs: entrypoint.sh, not uvicorn alone."""
    cmds = [
        line
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.startswith("CMD ")
    ]
    assert json.loads(cmds[-1].removeprefix("CMD ")) == [
        "/bin/sh",
        "/app/entrypoint.sh",
    ]


# Answers what deploy_production.sh asks, from FAKE_* variables, and logs every call.
GCLOUD = """#!/bin/sh
printf '%s\\n' "$*" >> "$LOG"
case "$*" in
"projects describe"*"value(name)"*) echo Causematch ;;
"projects describe"*"value(projectNumber)"*) echo "$FAKE_PROJECT_NUMBER" ;;
"storage buckets describe"*)
	[ "$FAKE_BUCKET_NUMBER" != missing ] || exit 1
	echo "$FAKE_BUCKET_NUMBER"
	;;
"secrets describe GOOGLE"*) exit 1 ;;
"run services describe"*) echo https://causematch-x.a.run.app ;;
esac
"""


def deploy(tmp_path, script="deploy_production.sh", **env):
    """Run a deploy script against the fake gcloud; (returncode, stderr, calls)."""
    bin_dir, log = tmp_path / "bin", tmp_path / "gcloud.log"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gcloud").write_text(GCLOUD)
    (bin_dir / "gcloud").chmod(0o755)
    # never the real one: a deploy ends by making a public release
    (bin_dir / "gh").write_text('#!/bin/sh\nprintf "gh %s\\n" "$*" >> "$LOG"\n')
    (bin_dir / "gh").chmod(0o755)
    log.write_text("")
    path = f"{bin_dir}:/usr/bin:/bin"
    assert shutil.which("gcloud", path=path) == str(bin_dir / "gcloud")
    base = {
        "PATH": path,
        "LOG": str(log),
        "CPU_ALWAYS_ALLOCATED": "1",
        "CONTACT_EMAIL": "hello@causematch.test",
        "FAKE_PROJECT_NUMBER": "111",
        "FAKE_BUCKET_NUMBER": "111",
    }
    r = subprocess.run(
        ["bash", str(ROOT / "scripts" / script)],
        check=False,
        env=base | env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return r.returncode, r.stderr, log.read_text().splitlines()


def deployed(calls):
    return [c for c in calls if c.startswith("run deploy")]


def test_production_deploys_only_to_a_litestream_bucket_in_its_own_project(tmp_path):
    rc, err, calls = deploy(tmp_path)
    assert rc == 0, err
    bucket = "storage buckets describe gs://causematch-la-litestream --raw"
    assert any(c.startswith(bucket) for c in calls)
    assert len(deployed(calls)) == 1
    # high school students are on, and one setting stops new ones
    assert "CAUSEMATCH_TEENS=1;" in deployed(calls)[0]
    rc, _, calls = deploy(tmp_path, CAUSEMATCH_TEENS="0")
    assert rc == 0 and "CAUSEMATCH_TEENS=0;" in deployed(calls)[0]

    # another project's bucket (a squatted name), no bucket, an empty answer, and no
    # project number to compare with
    for env in (
        {"FAKE_BUCKET_NUMBER": "222"},
        {"FAKE_BUCKET_NUMBER": "missing"},
        {"FAKE_BUCKET_NUMBER": ""},
        {"FAKE_PROJECT_NUMBER": "", "FAKE_BUCKET_NUMBER": ""},
    ):
        rc, err, calls = deploy(tmp_path, **env)
        assert rc == 1 and "gs://causematch-la-litestream" in err
        assert deployed(calls) == []
        assert not any(c.startswith("secrets") for c in calls)  # checked before them


@pytest.mark.parametrize(
    "env",
    [
        {"SERVICE": "causematch-preview"},
        {"SERVICE_ACCOUNT": "causematch-preview@causematch-la.iam.gserviceaccount.com"},
    ],
)
def test_production_refuses_the_previews_service_or_account(tmp_path, env):
    rc, err, calls = deploy(tmp_path, **env)
    assert rc == 1 and "names the preview" in err
    assert calls == []


@pytest.mark.parametrize(
    "env, why",
    [
        ({"SERVICE": "causematch"}, "is not causematch-preview"),
        (
            {
                "SERVICE": "projects/causematch-la/locations/us-west1/services/causematch"
            },
            "is not causematch-preview",
        ),
        ({"SERVICE": "causematch-preview/../causematch"}, "is not causematch-preview"),
        (
            {
                "SERVICE_ACCOUNT": "causematch-prod@causematch-la.iam.gserviceaccount.com"
            },
            "names production",
        ),
    ],
)
def test_the_preview_refuses_productions_service_or_account(tmp_path, env, why):
    rc, err, calls = deploy(tmp_path, "deploy_preview.sh", HOME=str(tmp_path), **env)
    assert rc == 1 and why in err
    assert calls == []


@pytest.mark.parametrize(
    "service", ["causematch-preview", "causematch-preview-katie-2"]
)
def test_the_preview_deploys_to_a_preview_service_name(tmp_path, service):
    """Past the name check: the first gcloud call (the project's name) is made. The seed
    is missing here, so it stops after that, before copying or deploying anything."""
    rc, err, calls = deploy(
        tmp_path, "deploy_preview.sh", HOME=str(tmp_path), SERVICE=service
    )
    assert rc == 1 and "is missing" in err and "refusing" not in err
    assert calls and calls[0].startswith("projects describe")
    assert deployed(calls) == []


def test_the_preview_fakes_email_and_has_no_texts():
    """Fake email: the demo's addresses never get real email (the rest only with the mail
    secrets, test_the_preview_reuses_only_productions_mail_secrets). No SMS, fake or real: its pages say
    "email" where production's do (notify.texts_on), and the beta collects no numbers."""
    script = (ROOT / "scripts" / "deploy_preview.sh").read_text()
    (env,) = [line for line in script.splitlines() if "--set-env-vars" in line]
    assert "CAUSEMATCH_FAKE_EMAIL=1;" in env
    assert "SMS" not in env and "TWILIO" not in script


# Answers what deploy_preview.sh asks: the SMTP_*_PROD secrets named in FAKE_SECRETS exist.
PREVIEW_GCLOUD = """#!/bin/sh
printf '%s\\n' "$*" >> "$LOG"
case "$*" in
"projects describe"*"value(name)"*) echo Causematch ;;
"secrets describe "*)
	set -- $*
	case " $FAKE_SECRETS " in *" $3 "*) echo "$3" ;; *) exit 1 ;; esac
	;;
"run services describe"*) echo https://causematch-preview-x.a.run.app ;;
esac
"""


def deploy_preview(tmp_path, **env):
    """Run deploy_preview.sh against the fake gcloud and a stand-in seed folder."""
    bin_dir, log, seed = tmp_path / "bin", tmp_path / "gcloud.log", tmp_path / "seed"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gcloud").write_text(PREVIEW_GCLOUD)
    (bin_dir / "gcloud").chmod(0o755)
    for d in ("logos-raw", "photos-raw"):
        (seed / d).mkdir(parents=True, exist_ok=True)
    (seed / "orgs.json").write_text("[]")
    log.write_text("")
    base = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "LOG": str(log),
        "SEED_SRC": str(seed),
        "FAKE_SECRETS": "SMTP_USERNAME_PROD SMTP_PASSWORD_PROD",
    }
    r = subprocess.run(
        ["bash", str(ROOT / "scripts" / "deploy_preview.sh")],
        check=False,
        env=base | env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert not (ROOT / "preview-seed").exists()
    return r.returncode, r.stderr, deployed(log.read_text().splitlines())


def _secrets(call):
    return shlex.split(call)[shlex.split(call).index("--set-secrets") + 1].split(",")


def _mail_secrets(call):
    return sorted(s for s in _secrets(call) if s.startswith("SMTP_"))


def test_the_preview_reuses_only_productions_mail_secrets(tmp_path):
    """Real email with both SMTP_*_PROD, the only _PROD names it ever gets, and none of
    them when its own SMTP_*_STAGING pair exists; none with STAGING_REAL_EMAIL=0 or
    without a pair; one of a pair alone is refused. CPU stays throttled unless asked."""
    rc, err, (call,) = deploy_preview(tmp_path)
    assert rc == 0, err
    assert (
        sorted(s for s in _secrets(call) if "_PROD" in s)
        == _mail_secrets(call)
        == [
            "SMTP_PASSWORD=SMTP_PASSWORD_PROD:latest",
            "SMTP_USERNAME=SMTP_USERNAME_PROD:latest",
        ]
    )
    assert "--cpu-throttling" in shlex.split(call)
    assert "CAUSEMATCH_FAKE_EMAIL=1" in call  # the demo's addresses stay fake
    assert ";SMTP_MAX_PER_DAY=50;" in call  # a share of the account production uses
    both = "SMTP_USERNAME_STAGING SMTP_PASSWORD_STAGING SMTP_USERNAME_PROD SMTP_PASSWORD_PROD"
    rc, err, (call,) = deploy_preview(tmp_path, FAKE_SECRETS=both)
    assert rc == 0 and not any("_PROD" in s for s in _secrets(call))
    assert _mail_secrets(call) == [
        "SMTP_PASSWORD=SMTP_PASSWORD_STAGING:latest",
        "SMTP_USERNAME=SMTP_USERNAME_STAGING:latest",
    ]
    rc, err, (call,) = deploy_preview(tmp_path, CPU_ALWAYS_ALLOCATED="1")
    assert rc == 0 and "--no-cpu-throttling" in shlex.split(call)
    for env in ({"STAGING_REAL_EMAIL": "0"}, {"FAKE_SECRETS": ""}):
        rc, err, (call,) = deploy_preview(tmp_path, **env)
        assert rc == 0 and not any("_PROD" in s for s in _secrets(call)), env
        assert "--cpu-throttling" in shlex.split(call) and "SMTP_" not in call
    for env in (
        {"FAKE_SECRETS": "SMTP_USERNAME_PROD"},
        {"FAKE_SECRETS": "SMTP_PASSWORD_STAGING SMTP_USERNAME_PROD SMTP_PASSWORD_PROD"},
        {"STAGING_REAL_EMAIL": "yes"},
        {"CPU_ALWAYS_ALLOCATED": "yes"},
    ):
        rc, err, calls = deploy_preview(tmp_path, **env)
        assert rc == 1 and calls == [], env


ALERTS_GCLOUD = """#!/bin/sh
printf '%s\\n' "$*" >> "$LOG"
case "$*" in
"projects describe"*) echo "$NAME" ;;
"run services describe"*) echo https://causematch-x-uw.a.run.app ;;
*"channels create"*) echo projects/p/notificationChannels/1 ;;
*"uptime create"*) echo projects/p/uptimeCheckConfigs/login-1 ;;
*"policies list"*) printf '%s\\n' "$POLICIES" ;;
esac
"""


def alerts(tmp_path, *args, email="ops@example.org", name="Causematch", policies=""):
    """Run setup_alerts.sh against a fake gcloud; (returncode, its create commands)."""
    gcloud, log = tmp_path / "gcloud", tmp_path / "calls.log"
    gcloud.write_text(ALERTS_GCLOUD)
    gcloud.chmod(0o755)
    log.write_text("")
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(log), "NAME": name}
    r = subprocess.run(
        [str(ROOT / "scripts" / "setup_alerts.sh"), *args],
        check=False,
        env=env | {"ALERT_EMAIL": email, "POLICIES": policies},
        capture_output=True,
        text=True,
        timeout=10,
    )
    return r.returncode, [c for c in log.read_text().splitlines() if " create" in c]


def test_alerts_are_only_made_with_apply_and_only_when_missing(tmp_path):
    assert alerts(tmp_path) == (0, [])
    assert alerts(tmp_path, "--apply", name="Someone else's") == (1, [])
    assert alerts(tmp_path, "--apply", email="")[0] == 1

    rc, made = alerts(tmp_path, "--apply", policies="Causematch: site down")
    policies = [
        json.loads(c.split("--policy ", 1)[1]) for c in made if "policies create" in c
    ]
    assert rc == 0 and len(made) == 5  # the channel, the check and three alerts
    assert [p["displayName"] for p in policies] == [
        "Causematch: email limit reached",
        "Causematch: Gmail refused to send",
        "Causematch: server errors",
    ]
    for p in policies:
        assert p["notificationChannels"] == ["projects/p/notificationChannels/1"]


def test_a_release_is_named_by_the_day_and_made_once_per_commit(tmp_path):
    """scripts/release.sh on a throwaway repo, with a fake gh."""
    bin_dir, log = tmp_path / "bin", tmp_path / "gh.log"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$LOG"\n')
    (bin_dir / "date").write_text("#!/bin/sh\necho 2027-01-05\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    log.write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "LOG": str(log),
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    repo = tmp_path / "repo"

    def git(*args, cwd=repo):
        who = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        subprocess.run(["git", *who, *args], cwd=cwd, env=env, check=True)

    def commit(name):
        (repo / name).write_text(name)
        git("add", "-A")
        git("commit", "-qm", name)

    def release():
        log.write_text("")
        r = subprocess.run(
            ["bash", str(repo / "scripts/release.sh"), "rev-1"],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return r.returncode, log.read_text()

    git("init", "-q", "--bare", "-b", "main", str(tmp_path / "origin"), cwd=tmp_path)
    git("clone", "-q", str(tmp_path / "origin"), str(repo), cwd=tmp_path)
    (repo / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/release.sh", repo / "scripts")
    commit("one")
    git("push", "-q", "origin", "HEAD:main")

    rc, made = release()
    assert rc == 0 and made.startswith("release create 2027-01-05 --target ")
    assert "rev-1" in made and "--generate-notes" not in made  # the first one
    git("tag", "2027-01-05")
    assert release() == (0, "")  # this commit has its release

    commit("two")
    rc, made = release()
    assert rc == 1 and made == ""  # not on main yet
    git("push", "-q", "origin", "HEAD:main")
    rc, made = release()
    assert rc == 0 and made.startswith("release create 2027-01-05.2 ")
    assert "--generate-notes --notes-start-tag 2027-01-05" in made

    (repo / "stray").write_text("x")
    rc, made = release()
    assert rc == 1 and made == ""

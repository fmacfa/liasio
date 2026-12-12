const {test} = require("node:test");
const assert = require("node:assert/strict");
const {spawnSync} = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

// Keep both Compose and the backup destination inside a disposable fixture.
function backup(t, services, failAt = "") {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "liasio-backup-"));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  fs.mkdirSync(path.join(root, "scripts"));
  for (const file of ["backup.sh", "backup_manifest.py"]) {
    fs.copyFileSync(path.join(__dirname, "..", file), path.join(root, "scripts", file));
  }
  fs.writeFileSync(path.join(root, "docker"), `#!/bin/sh
set -eu
echo "$*" >> calls
if [ "$2" = "$FAIL_AT" ]; then exit 13; fi
case "$2" in
  ps) printf '%s\\n' "$SERVICES" ;;
  exec|run) echo fixture ;;
esac
`, {mode: 0o700});
  const result = spawnSync("bash", ["scripts/backup.sh"], {
    cwd: root,
    env: {...process.env, PATH: root + path.delimiter + process.env.PATH, SERVICES: services, FAIL_AT: failAt},
    encoding: "utf8",
  });
  const calls = fs.readFileSync(path.join(root, "calls"), "utf8").trim().split("\n");
  return {root, calls, result};
}

test("backup stops before writing anything when the service inventory fails", t => {
  const {root, calls, result} = backup(t, "", "ps");
  assert.equal(result.status, 13);
  assert.equal(calls.length, 1);
  assert.equal(fs.existsSync(path.join(root, "backups")), false);
});

test("failure restarts only previously active writers, including webhook workers", t => {
  const {calls, result} = backup(t, "app\nwebhooks\nmail\ndb", "exec");
  assert.equal(result.status, 13);
  assert.equal(calls[1], "compose stop -t 330 app webhooks mail");
  assert.equal(calls.at(-1), "compose start app webhooks mail");
  assert.doesNotMatch(result.stdout, /Backup created/);
});

test("a successful backup records both checksums even if the writers were stopped", t => {
  const {root, calls, result} = backup(t, "db");
  assert.equal(result.status, 0, result.stderr);
  assert.equal(calls.length, 3);
  const directory = result.stdout.match(/Backup created in (backups\/[^ ]+)\. Encrypt/)[1];
  const manifest = JSON.parse(fs.readFileSync(path.join(root, directory, "checksums.json")));
  assert.deepEqual(Object.keys(manifest.files), ["database.sql", "files.tar.gz"]);
});

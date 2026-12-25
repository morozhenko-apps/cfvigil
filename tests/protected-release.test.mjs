import test from "node:test";
import assert from "node:assert/strict";
import {existsSync,readFileSync} from "node:fs";

const read=p=>readFileSync(new URL("../"+p,import.meta.url),"utf8").replace(/\r\n/g,"\n");
const release=read(".github/workflows/protected-release.yml");
const publisher=read("scripts/r2_release.py");

test("no dev push or workflow dispatch can publish CFVigil",()=>{
  assert.match(release,/^on:\n  push:\n    tags: \['v\*'\]/m);
  assert.match(release,/git fetch --no-tags origin main/);
  assert.match(release,/git rev-parse origin\/main\^\{commit\}/);
  assert.match(release,/scripts\/candidate-version\.mjs --check-tag/);
  assert.doesNotMatch(release,/workflow_dispatch:|branches: \[dev\]/);
  assert.match(release,/APPROVED_TAG.*CFVIGIL_RELEASE_APPROVED_TAG/);
  assert.match(release,/environment: cfvigil-release/);
  // GitHub Actions uses double-brace expressions; malformed single braces
  // must fail source checks before an approved production tag ever exists.
  assert.match(release,/\$\{\{\s*github\.ref_name\s*\}\}/);
  assert.match(release,/\$\{\{\s*vars\.CFVIGIL_RELEASE_APPROVED_TAG\s*\}\}/);
  assert.match(release,/\$\{\{\s*needs\.publish\.outputs\.receipt\s*\}\}/);
  assert.doesNotMatch(release,/\$\{\s+(?:github|vars|secrets|needs|runner|steps)\./);
});

test("protected release tag validation has real GPG and dpkg prerequisites",()=>{
  const admit=release.slice(0,release.indexOf("\n  linux:"));
  const install=admit.indexOf("sudo apt-get install -y --no-install-recommends dpkg-dev gnupg gpgv");
  const verify=admit.indexOf("python3 -m unittest discover -s tests -p 'test_release_*.py'");
  assert.ok(install >= 0 && verify > install,"real signed-APT integration dependencies must precede tag validation");
});

test("publication orders aggregate gate, R2 and GitHub metadata ahead of cleanup",()=>{
  assert.match(release,/python" scripts\/r2_release\.py/);
  assert.match(release,/--receipt "\$RUNNER_TEMP\/publication-receipt\.json"/);
  assert.match(release,/needs: \[validate, linux, windows, build-gate, sign-apt, publish, github-release\]/);
  assert.match(release,/needs: \[validate, build-gate, publish\]/);
  assert.match(release,/needs: \[validate, linux, windows, build-gate\]/);
  assert.match(release,/needs: \[validate, linux, windows, build-gate, sign-apt\]/);
  assert.match(release,/scripts\/cleanup-published-artifacts\.mjs/);
  assert.match(release,/name: cfvigil-release-linux/);
  assert.match(release,/name: cfvigil-release-windows/);
  assert.match(release,/retention-days: 1/);
  assert.match(release,/scripts\/github_release_metadata\.py/);
  assert.doesNotMatch(release,/gh release upload|gh release create.*\*\.deb/);
});

test("publication scopes credentials, R2 prefix and GitHub write permissions",()=>{
  assert.match(release,/CFVIGIL_R2_ACCESS_KEY_ID/);
  assert.match(release,/CFVIGIL_R2_SECRET_ACCESS_KEY/);
  assert.match(release,/CFVIGIL_APT_SIGNING_SUBKEY_BASE64/);
  assert.doesNotMatch(release,/REPOTICKER_|repoticker-release|self-hosted/);
  assert.equal((release.match(/actions: write/g)||[]).length,1);
  assert.match(publisher,/PREFIX = "dist\/CFVigil\/"/);
  assert.match(publisher,/BUCKET = "app-dist"/);
  assert.match(publisher,/base_url/);
  assert.match(publisher,/public_readback/);
  assert.match(publisher,/linux\/InRelease/);
  assert.match(publisher,/latest_manifest/);
  assert.match(publisher,/latest\.json/);
});

test("release uses direct app-dist custom domain and no Worker dependency",()=>{
  assert.match(publisher,/BUCKET = "app-dist"/);
  assert.match(publisher,/PREFIX = "dist\/CFVigil\/"/);
  assert.match(publisher,/BASE = "https:\/\/download\.morozhenko\.com\/"/);
  assert.match(publisher,/upload\(client, "latest\.json"/);
  assert.doesNotMatch(release,/wrangler deploy|cfvigil-download|cloudflare worker/);
  assert.doesNotMatch(publisher,/cfvigil-dist|pool\/main\/|dists\/stable/);
});

test("release artifact handoff paths match the verified Linux and Windows staging directories", () => {
  // GitHub interpolates double-braced expressions; any trailing brace is a
  // literal path character and silently breaks artifact upload/download.
  assert.doesNotMatch(release,/\$\{\{[^}\n]+\}\}\}/);
  for (const platform of ["linux","windows"]) {
    assert.equal(release.split("\n").filter(line =>
      line.includes("artifact-ids:") && line.includes("needs."+platform+".outputs.artifact_id")).length,3);
    assert.ok(release.includes("runner.temp }}/release/"+platform+"/candidate.json"));
  }
  assert.match(release,/artifact-ids: \$\{\{ needs\.build-gate\.outputs\.manifest_id \}\}/);
  assert.match(release,/scripts\/release_transport\.py create/);
  assert.match(release,/scripts\/release_transport\.py verify/);
  assert.match(release,/METADATA_ACCEPTANCE: \$\{\{ needs\.github-release\.outputs\.acceptance \}\}/);
  assert.doesNotMatch(release,/path:.*release\/(?:linux|windows)\/\*/);
  assert.match(release,/--target "\$RUNNER_TEMP\/release\/linux"/);
  assert.match(release,/--target "\$folder"/);
});


test("GivenPublishedRelease_WhenMainlineIsInspected_ThenRetiredRecoveryCannotGrantPublicationAuthority",()=>{
  for(const path of [".github/workflows/recover-release.yml","scripts/release_recovery.py"]){
    assert.equal(existsSync(new URL("../"+path,import.meta.url)),false,path);
  }
  assert.match(release,/tags: \['v\*'\]/);
  assert.match(release,/environment: cfvigil-release/);
  assert.doesNotMatch(release,/release-recovery|workflow_dispatch:/);
});


test("signed APT retry transport is public metadata only and signing credentials stay isolated",()=>{
  const sign=release.slice(release.indexOf("\n  sign-apt:"),release.indexOf("\n  publish:"));
  const publish=release.slice(release.indexOf("\n  publish:"),release.indexOf("\n  github-release:"));
  assert.match(sign,/environment: cfvigil-release/);
  assert.match(sign,/CFVIGIL_APT_SIGNING_SUBKEY_BASE64/);
  assert.doesNotMatch(sign,/CFVIGIL_R2_ACCESS_KEY_ID|CFVIGIL_R2_SECRET_ACCESS_KEY/);
  assert.match(sign,/scripts\/signed_apt_transport\.py freeze/);
  const names=[...sign.matchAll(/^\s+\$\{\{ runner\.temp \}\}\/signed-apt\/(.+)$/gm)].map(x=>x[1]).sort();
  assert.deepEqual(names,["InRelease","Packages","Packages.gz","cfvigil-archive-keyring.gpg"]);
  assert.match(sign,/retention-days: 1/);
  assert.match(publish,/environment: cfvigil-release/);
  assert.match(publish,/artifact-ids: \$\{\{ needs\.sign-apt\.outputs\.artifact_id \}\}/);
  assert.match(publish,/scripts\/signed_apt_transport\.py restore/);
  assert.doesNotMatch(publish,/SIGNING_SUBKEY_BASE64|SUBKEY_PASSPHRASE|gpg --homedir/);
  assert.ok(publish.indexOf("scripts/signed_apt_transport.py restore")<publish.indexOf("scripts/r2_release.py"));
  assert.match(release,/APT_ID: \$\{\{ needs\.sign-apt\.outputs\.artifact_id \}\}/);
});

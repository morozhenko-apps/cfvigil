import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {validateR2Receipt,deletePublishedArtifacts,deleteExactReleaseArtifacts} from "../scripts/cleanup-published-artifacts.mjs";

const BASE = "https://download.morozhenko.com/dist/CFVigil/";
const HASH = "a".repeat(64);
const COMMIT = "b".repeat(40);
// Mirror the exact receipt file lists emitted by r2_release.py.
const filesFor = (name, ext) => {
  if (name === "cfvigil-release-linux") return [
    "linux/cfvigil_0.1.0_amd64.deb",
    "linux/cfvigil_0.1.0_amd64.deb.sha256",
    "linux/CFVigil-0.1.0-linux-x64.AppImage",
    "linux/CFVigil-0.1.0-linux-x64.AppImage.sha256",
    "linux/CFVigil-0.1.0-linux-x64.tar.gz",
    "linux/CFVigil-0.1.0-linux-x64.tar.gz.sha256",
    "linux/cf-vigil-0.1.0-1.x86_64.rpm",
    "linux/cf-vigil-0.1.0-1.x86_64.rpm.sha256"
  ];
  if (name === "cfvigil-release-windows") return [
    "windows/CFVigil-Setup-0.1.0-win-x64.exe",
    "windows/CFVigil-Setup-0.1.0-win-x64.exe.sha256"
  ];
  return [name + ext];
};
const record = (name, run_id, ext) => ({
  name,run_id,files:filesFor(name,ext).map(relative => ({
    url:BASE + relative,sha256:HASH,readback_sha256:HASH,
    size:12345,readback_size:12345,readback_status:200
  }))
});
const receipt = () => ({
  schema:1,product:"CFVigil",version:"0.1.0",commit:COMMIT,
  base_url:"https://download.morozhenko.com/dist/CFVigil/",
  latest:{url:BASE+"latest.json",sha256:HASH,readback_sha256:HASH,
    size:12345,readback_size:12345,readback_status:200},
  artifacts:[
    record("cfvigil-release-linux",51,".deb"),
    record("cfvigil-release-windows",51,".exe")
  ]
});

test("cleanup requires verified public R2 receipt before any network call", async () => {
  validateR2Receipt(receipt());
  for (const invalid of [
    {...receipt(),artifacts:[]},
    {...receipt(),base_url:"https://download.morozhenko.com/dist/RepoTicker/"},
    {...receipt(),commit:"bad"},
    {...receipt(),artifacts:[receipt().artifacts[0],receipt().artifacts[0]]},
    {...receipt(),artifacts:[receipt().artifacts[0],record("repoticker-release",51,".exe")]},
    {...receipt(),artifacts:[receipt().artifacts[0],{...receipt().artifacts[1],
      files:[{...receipt().artifacts[1].files[0],readback_sha256:"f".repeat(64)}]}]}
  ]) {
    let called=false;
    await assert.rejects(deletePublishedArtifacts(invalid,"token",()=>{
      called=true;throw Error("network");
    }));
    assert.equal(called,false);
  }
});

test("cleanup cannot delete source archives unless final latest.json is verified",async()=>{
  for(const [name,mutate] of [
    ["missing",r=>delete r.latest],
    ["foreign-pointer",r=>r.latest.url=BASE+"windows/latest.json"],
    ["truncated",r=>r.latest.readback_size--],
    ["tampered",r=>r.latest.readback_sha256="f".repeat(64)],
    ["failed-http",r=>r.latest.readback_status=404]
  ]) {
    const input=receipt();
    mutate(input);
    let invoked=0;
    await assert.rejects(deletePublishedArtifacts(
      input,"offline-test-token",async()=>{invoked++;throw Error("unexpected");}
    ),/final latest\.json/,name);
    assert.equal(invoked,0,name+": no GitHub requests");
  }
});

test("cleanup deletes only matching artifacts and independently confirms removal", async () => {
  const items = new Map([
    [51,[{id:101,name:"cfvigil-release-linux",workflow_run:{id:51,head_sha:COMMIT}},
      {id:111,name:"unrelated-build",workflow_run:{id:51,head_sha:COMMIT}},
      {id:102,name:"cfvigil-release-windows",workflow_run:{id:51,head_sha:COMMIT}}]]
  ]);
  const deleted=[];
  const request=async (url,options={})=>{
    const list=url.match(/\/actions\/runs\/(\d+)\/artifacts\?/);
    if(list)return {status:200,json:async()=>({artifacts:items.get(Number(list[1]))})};
    const del=url.match(/\/actions\/artifacts\/(\d+)$/);
    assert.ok(del);
    const id=Number(del[1]);
    if(options.method==="GET")return {status:[...items.values()].flat().some(a=>a.id===id)?200:404};
    assert.equal(options.method,"DELETE");
    deleted.push(id);
    for(const [run,arr] of items) items.set(run,arr.filter(a=>a.id!==id));
    return {status:204};
  };
  assert.equal(await deletePublishedArtifacts(receipt(),"token",request),2);
  assert.deepEqual(deleted,[101,102]);
  assert.equal(items.get(51).length,1,"unrelated artifacts untouched");
  assert.equal(await deletePublishedArtifacts(receipt(),"token",request),0);
});

test("foreign commit SHA refuses deletion", async () => {
  let deleted=false;
  const request=async (url,options={})=>{
    if(options.method==="DELETE")deleted=true;
    return {status:200,json:async()=>({artifacts:[{
      id:101,name:"cfvigil-release-linux",
      workflow_run:{id:51,head_sha:"f".repeat(40)}
    }]})};
  };
  await assert.rejects(deletePublishedArtifacts(receipt(),"token",request),/different build/);
  assert.equal(deleted,false);
});

test("candidates use minimum GitHub artifact retention and no release publishing", () => {
  const read=p=>readFileSync(new URL("../"+p,import.meta.url),"utf8");
  for(const path of [".github/workflows/package-candidate.yml",
    ".github/workflows/windows-candidate.yml"]) {
    const workflow=read(path).replace(/\r\n/g,"\n");
    assert.match(workflow,/retention-days: 1/);
    assert.doesNotMatch(workflow,/retention-days:\s*[2-9]/);
    assert.doesNotMatch(workflow,/gh release create|contents:\s*write/);
  }
  assert.doesNotMatch(read(".github/workflows/package-candidate.yml"),/cfvigil-cargo-lock-for-review/);
});


test("Mode B: missing or malformed publication receipts never trigger GitHub DELETE",async()=>{
  const invalidFiles=[
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],files:[]
    }]},
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],files:[{
        ...receipt().artifacts[1].files[0],readback_status:404
      }]
    }]},
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],files:[{
        ...receipt().artifacts[1].files[0],readback_size:12344
      }]
    }]},
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],files:[{
        ...receipt().artifacts[1].files[0],
        url:"https://evil.example/release.exe"
      }]
    }]},
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],files:[{
        ...receipt().artifacts[1].files[0],sha256:"invalid"
      }]
    }]},
    {...receipt(),artifacts:[receipt().artifacts[0],{
      ...receipt().artifacts[1],run_id:0
    }]},
  ];
  for(const invalid of invalidFiles) {
    let calls=0;
    await assert.rejects(
      deletePublishedArtifacts(invalid,"test-only-token",()=>{calls++;throw Error("network forbidden");})
    );
    assert.equal(calls,0,"no network call before receipt validation");
  }
});

test("Mode B: GitHub artifact listing errors and ambiguous matches block cleanup",async()=>{
  const scenarios=[
    {status:403,data:{artifacts:[]},message:/Could not list/},
    {status:200,data:{artifacts:null},message:/Malformed/},
    {status:200,data:{artifacts:Array.from({length:101},(_,id)=>({id}))},message:/Malformed/},
    {status:200,data:{artifacts:[
      {id:11,name:"cfvigil-release-linux",workflow_run:{id:51,head_sha:COMMIT}},
      {id:12,name:"cfvigil-release-linux",workflow_run:{id:51,head_sha:COMMIT}}
    ]},message:/Ambiguous/},
  ];
  for(const scenario of scenarios){
    let deleted=false;
    const request=async (_url,options={})=>{
      if(options.method==="DELETE")deleted=true;
      return {status:scenario.status,json:async()=>scenario.data};
    };
    await assert.rejects(
      deletePublishedArtifacts(receipt(),"test-only-token",request),scenario.message
    );
    assert.equal(deleted,false,"never delete after unverified GitHub listing");
  }
});

test("Mode B: failed delete and failed post-delete confirmation cannot report completion",async()=>{
  const artifact={id:101,name:"cfvigil-release-linux",
    workflow_run:{id:51,head_sha:COMMIT}};
  for(const failure of ["delete-fails","still-listed"]) {
    let calls=0;
    const request=async(url,options={})=>{
      calls++;
      if(options.method==="DELETE")
        return {status:failure==="delete-fails"?503:204};
      if(url.includes("/runs/51/"))
        return {status:200,json:async()=>({artifacts:[artifact]})};
      return {status:200,json:async()=>({artifacts:[]})};
    };
    await assert.rejects(
      deletePublishedArtifacts(receipt(),"test-only-token",request),
      failure==="delete-fails"?/cleanup failed/:/remains/
    );
    assert.ok(calls>=2);
  }
});

test("Mode B: cleanup with no credentials or missing archived runs must fail closed or be idempotent",async()=>{
  let calls=0;
  await assert.rejects(deletePublishedArtifacts(receipt(),"",()=>{calls++;}),/Missing Actions-write/);
  assert.equal(calls,0);
  const request=async()=>({status:200,json:async()=>({artifacts:[]})});
  assert.equal(await deletePublishedArtifacts(receipt(),"test-only-token",request),0);
});

test("Mode B complete platform receipts reject wrong file sets before any GitHub request",async()=>{
  validateR2Receipt(receipt());
  const rejected=[
    ...receipt().artifacts.flatMap((artifact,index)=>artifact.files.map((file,fileIndex)=>
      ["missing "+file.url.split("/").pop(),r=>r.artifacts[index].files.splice(fileIndex,1)])),
    ["missing Linux checksum",r=>r.artifacts[0].files.pop()],
    ["missing Windows executable",r=>r.artifacts[1].files.shift()],
    ["duplicated Linux entry",r=>r.artifacts[0].files[3].url=r.artifacts[0].files[0].url],
    ["Linux artifact with Windows URL",r=>r.artifacts[0].files[0].url=r.artifacts[1].files[0].url],
    ["Windows artifact with Linux URL",r=>r.artifacts[1].files[0].url=r.artifacts[0].files[0].url],
    ["unexpected extra package",r=>r.artifacts[1].files.push({...r.artifacts[1].files[0],url:BASE+"windows/other.exe"})],
    ["different version",r=>r.artifacts[1].files[0].url=
      r.artifacts[1].files[0].url.replace("0.1.0-win","0.1.1-win")],
    ["query string",r=>r.artifacts[0].files[0].url+="?download=1"],
    ["URL fragment",r=>r.artifacts[0].files[0].url+="#fragment"],
    ["user information",r=>r.artifacts[0].files[0].url=
      r.artifacts[0].files[0].url.replace("https://","https://user@")],
    ["alternate port",r=>r.artifacts[0].files[0].url=
      r.artifacts[0].files[0].url.replace(".com/",".com:8443/")],
    ["encoded filename",r=>r.artifacts[0].files[0].url=
      r.artifacts[0].files[0].url.replace("cfvigil_","%63fvigil_")],
    ["path traversal",r=>r.artifacts[0].files[0].url=
      r.artifacts[0].files[0].url.replace("/linux/","/linux/../windows/")],
    ["wrong file extension",r=>r.artifacts[1].files[0].url+=".zip"],
  ];
  for(const [label,mutate] of rejected){
    const corrupted=structuredClone(receipt());
    mutate(corrupted);
    let requests=0;
    await assert.rejects(deletePublishedArtifacts(
      corrupted,"test-only-credential",async()=>{requests++;throw Error("forbidden");}
    ),/Incomplete or mismatched CFVigil R2 platform receipt/,label);
    assert.equal(requests,0,label+": malformed receipt must never access GitHub");
  }
});

test("Mode B mixed-run receipt cannot authorize cleanup of either archive",async()=>{
  const bad=structuredClone(receipt());
  bad.artifacts[1].run_id=52;
  let calls=0;
  await assert.rejects(deletePublishedArtifacts(
    bad,"test-only-token",()=>{calls++;throw Error("network forbidden");}
  ),/same source run/);
  assert.equal(calls,0);
});

test("Mode B verify both archive provenances before deleting either",async()=>{
  const scenarios=[
    ["foreign second commit",
      {id:102,name:"cfvigil-release-windows",
        workflow_run:{id:51,head_sha:"f".repeat(40)}},/different build/],
    ["duplicate second archive",
      {id:102,name:"cfvigil-release-windows",
        workflow_run:{id:51,head_sha:COMMIT}},/Ambiguous/],
    ["malformed second archive identity",
      {id:0,name:"cfvigil-release-windows",
        workflow_run:{id:51,head_sha:COMMIT}},/different build/]
  ];
  for(const [name,second,expectedError] of scenarios){
    const artifacts=[
      {id:101,name:"cfvigil-release-linux",
        workflow_run:{id:51,head_sha:COMMIT}},
      second
    ];
    if(name==="duplicate second archive")
      artifacts.push({...second,id:103});
    const deleted=[];
    let listingCalls=0;
    const request=async(url,options={})=>{
      if(options.method==="DELETE"){
        const id=Number(url.match(/\/artifacts\/(\d+)$/)?.[1]);
        deleted.push(id);
        const pos=artifacts.findIndex(a=>a.id===id);
        if(pos>=0)artifacts.splice(pos,1);
        return {status:204};
      }
      listingCalls++;
      assert.match(url,/\/actions\/runs\/51\/artifacts\?/);
      return {status:200,json:async()=>({artifacts:[...artifacts]})};
    };
    await assert.rejects(
      deletePublishedArtifacts(receipt(),"test-only-token",request),
      expectedError,name
    );
    assert.deepEqual(deleted,[],name+": never delete Linux before inspecting Windows");
    assert.equal(listingCalls,1,name+": fetch both records in a single read-only preflight");
  }
});

test("Mode B same archive ID reused for two distinct platform names must not delete",async()=>{
  const artifacts=[
    {id:101,name:"cfvigil-release-linux",
      workflow_run:{id:51,head_sha:COMMIT}},
    {id:101,name:"cfvigil-release-windows",
      workflow_run:{id:51,head_sha:COMMIT}}
  ];
  let deletes=0;
  let lists=0;
  const request=async(url,options={})=>{
    if(options.method==="DELETE"){deletes++;return {status:204};}
    lists++;
    assert.match(url,/\/actions\/runs\/51\/artifacts\?/);
    return {status:200,json:async()=>({artifacts})};
  };
  await assert.rejects(
    deletePublishedArtifacts(receipt(),"test-only-token",request),/Ambiguous/
  );
  assert.equal(lists,1,"one read-only inventory for both platforms");
  assert.equal(deletes,0,"a duplicated ID must never authorize cleanup");
});


test("exact release cleanup requires frozen IDs and accepted metadata", async()=>{
  const input=receipt();
  const expected={run:51,commit:COMMIT,version:"0.1.0",metadata:"accepted",
    ids:{"cfvigil-release-linux":101,"cfvigil-release-windows":102,"cfvigil-release-manifest":103,"cfvigil-release-apt":104}};
  let rows=Object.entries(expected.ids).map(([name,id])=>({name,id,workflow_run:{id:51,head_sha:COMMIT}}));
  const deleted=[];
  const request=async(url,options={})=>{
    if(options.method==="DELETE"){
      const id=Number(url.split("/").pop());
      deleted.push(id); rows=rows.filter(a=>a.id!==id);
      return {status:204};
    }
    if(options.method==="GET")return {status:rows.some(a=>a.id===Number(url.split("/").pop()))?200:404};
    return {status:200,json:async()=>({artifacts:rows})};
  };
  await assert.rejects(deleteExactReleaseArtifacts(input,{...expected,metadata:"pending"},"token",request),/authority/);
  await assert.rejects(deleteExactReleaseArtifacts(input,{...expected,ids:{...expected.ids,"cfvigil-release-manifest":999}},"token",request),/identity/);
  assert.deepEqual(deleted,[]);
  assert.equal(await deleteExactReleaseArtifacts(input,expected,"token",request),4);
  assert.deepEqual(deleted,[101,102,103,104]);
  assert.equal(await deleteExactReleaseArtifacts(input,expected,"token",request),0);
});

const frozen = () => ({run:51,commit:COMMIT,version:"0.1.0",metadata:"accepted",
  ids:{"cfvigil-release-linux":101,"cfvigil-release-windows":102,"cfvigil-release-manifest":103,"cfvigil-release-apt":104}});
const rowsFor = expected => Object.entries(expected.ids).map(([name,id])=>({name,id,workflow_run:{id:51,head_sha:COMMIT}}));

test("confirmed exact 404 permits a stale run listing without repeated DELETE for both cleanup paths", async()=>{
  for (const exact of [false,true]) {
    const expected=frozen();
    const rows=rowsFor(expected);
    const deleted=[],readbacks=[];
    let lists=0;
    const request=async(url,options={})=>{
      if(url.includes("/actions/runs/")) {
        lists++;
        return {status:200,json:async()=>({artifacts:rows})}; // deliberately stale throughout
      }
      const id=Number(url.split("/").pop());
      if(options.method==="DELETE") {
        assert.ok(!deleted.includes(id),"never repeat an accepted DELETE");
        deleted.push(id);
        return {status:204};
      }
      assert.equal(options.method,"GET");
      readbacks.push(id);
      assert.ok(deleted.includes(id),"direct confirmation follows mutation");
      return {status:404};
    };
    const count=exact
      ? await deleteExactReleaseArtifacts(receipt(),expected,"token",request)
      : await deletePublishedArtifacts(receipt(),"token",request);
    const ids=exact?[101,102,103,104]:[101,102];
    assert.equal(count,ids.length);
    assert.deepEqual(deleted,ids);
    assert.deepEqual(readbacks,ids);
    assert.equal(lists,ids.length+2,"fresh inventory after each direct confirmation and before completion");
  }
});

test("exact readback status other than 404 cannot authorize further cleanup even if listing is empty", async()=>{
  for(const exact of [false,true])for(const status of [200,401,403,429,500]) {
    const expected=frozen();
    let rows=rowsFor(expected),deletes=0,reads=0;
    const request=async(url,options={})=>{
      if(url.includes("/actions/runs/"))return {status:200,json:async()=>({artifacts:rows})};
      if(options.method==="DELETE"){deletes++;rows=[];return {status:204};}
      assert.equal(options.method,"GET");
      reads++;
      return {status};
    };
    const operation=exact
      ? deleteExactReleaseArtifacts(receipt(),expected,"token",request)
      : deletePublishedArtifacts(receipt(),"token",request);
    await assert.rejects(operation,status===200?/remains/:/Could not confirm/);
    assert.deepEqual([deletes,reads],[1,1]);
  }
});

test("idempotent DELETE 404 requires exact absence proof and does not count as a deletion",async()=>{
  for(const exact of [false,true]) {
    const expected=frozen();
    const rows=rowsFor(expected);
    const deletes=[],reads=[];
    const request=async(url,options={})=>{
      if(url.includes("/actions/runs/"))return {status:200,json:async()=>({artifacts:rows})};
      const id=Number(url.split("/").pop());
      if(options.method==="DELETE") {deletes.push(id);return {status:404};}
      assert.equal(options.method,"GET");reads.push(id);return {status:404};
    };
    const count=exact
      ? await deleteExactReleaseArtifacts(receipt(),expected,"token",request)
      : await deletePublishedArtifacts(receipt(),"token",request);
    assert.equal(count,0);
    assert.deepEqual(deletes,exact?[101,102,103,104]:[101,102]);
    assert.deepEqual(reads,deletes);
  }
});

test("identity mismatch in a stale inventory after direct 404 blocks remaining DELETEs",async()=>{
  for(const exact of [false,true])for(const mutate of [
    rows=>rows[0].workflow_run.head_sha="f".repeat(40),
    rows=>rows[0].workflow_run.id=52,
    rows=>rows[0].id=999,
    rows=>rows[0].name="foreign",
    rows=>rows.push({...rows[0]}),
  ]) {
    const expected=frozen();
    const rows=rowsFor(expected);
    const deleted=[];
    const request=async(url,options={})=>{
      if(url.includes("/actions/runs/"))return {status:200,json:async()=>({artifacts:rows})};
      const id=Number(url.split("/").pop());
      if(options.method==="DELETE"){deleted.push(id);return {status:204};}
      assert.equal(options.method,"GET");mutate(rows);return {status:404};
    };
    const operation=exact
      ? deleteExactReleaseArtifacts(receipt(),expected,"token",request)
      : deletePublishedArtifacts(receipt(),"token",request);
    await assert.rejects(operation,/identity|different build|Ambiguous|Unexpected artifact name|Invalid artifact inventory/);
    assert.deepEqual(deleted,[101]);
  }
});

test("exact IDs omitted from initial inventory must be independently absent before any DELETE",async()=>{
  for(const status of [200,403,404]){
    const expected=frozen();
    let rows=rowsFor(expected).filter(a=>a.id!==104);
    const deletes=[],reads=[];
    const request=async(url,options={})=>{
      if(url.includes("/actions/runs/"))return {status:200,json:async()=>({artifacts:rows})};
      const id=Number(url.split("/").pop());
      if(options.method==="DELETE"){deletes.push(id);rows=rows.filter(a=>a.id!==id);return {status:204};}
      assert.equal(options.method,"GET");reads.push(id);return {status:id===104?status:404};
    };
    const operation=deleteExactReleaseArtifacts(receipt(),expected,"token",request);
    if(status===404) {
      assert.equal(await operation,3);
      assert.deepEqual(deletes,[101,102,103]);
      assert.deepEqual(reads,[104,101,102,103]);
    } else {
      await assert.rejects(operation,status===200?/remains/:/Could not confirm/);
      assert.deepEqual(deletes,[]);
      assert.deepEqual(reads,[104]);
    }
  }
});

test("native cleanup retains only the selected Snap and exact gate manifest", async()=>{
  const expected={...frozen(),snapSelected:true,ids:{...frozen().ids,"cfvigil-release-snap":105}};
  let rows=rowsFor(expected), deleted=[];
  const request=async(url,options={})=>{
    const id=Number(url.split("/").pop());
    if(options.method==="DELETE") {deleted.push(id); rows=rows.filter(a=>a.id!==id);return {status:204};}
    if(options.method==="GET") return {status:rows.some(a=>a.id===id)?200:404};
    return {status:200,json:async()=>({artifacts:rows})};
  };
  const complete=rows;
  rows=rows.filter(a=>a.id!==105);
  await assert.rejects(deleteExactReleaseArtifacts(receipt(),expected,"token",request),/Snap transport/);
  assert.deepEqual(deleted,[]);
  rows=complete;
  assert.equal(await deleteExactReleaseArtifacts(receipt(),expected,"token",request),3);
  assert.deepEqual(deleted,[101,102,104]);
  assert.deepEqual(rows.map(a=>a.id),[103,105]);
  assert.equal(await deleteExactReleaseArtifacts(receipt(),expected,"token",request),0);
});

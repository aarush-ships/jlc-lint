(function(){
  var PYODIDE="https://cdn.jsdelivr.net/pyodide/v0.27.2/full/";
  var $=function(id){return document.getElementById(id)};
  var out=$("out"), status=$("status"), run=$("run"), bom=$("bom"), db=$("db"), fmt=$("fmt"), sample=$("sample"), gate=$("gate");
  var py=null, ready=null, current=null, catalog=null;
  function say(t){status.textContent=t}
  function boot(){
    if(ready) return ready;
    say("Loading Python in your browser (first run downloads about 10 MB)…");
    ready=new Promise(function(res,rej){var s=document.createElement("script");s.src=PYODIDE+"pyodide.js";s.onload=res;s.onerror=function(){rej(new Error("Could not load Pyodide from cdn.jsdelivr.net"))};document.head.appendChild(s)})
    .then(function(){return loadPyodide({indexURL:PYODIDE})})
    .then(function(p){py=p;return py.loadPackage("sqlite3")})
    .then(function(){return fetch("./files.txt").then(function(r){if(!r.ok)throw new Error("files.txt "+r.status);return r.text()})})
    .then(function(list){
      var files=list.split("\n").filter(Boolean);
      return Promise.all(files.map(function(f){return fetch("./py/"+f).then(function(r){if(!r.ok)throw new Error(f+" "+r.status);return r.arrayBuffer()}).then(function(b){
        var dir="/lib/"+f.split("/").slice(0,-1).join("/");py.FS.mkdirTree(dir);py.FS.writeFile("/lib/"+f,new Uint8Array(b))})}))
    })
    .then(function(){py.runPython("import sys; sys.path.insert(0,'/lib'); import jlc_lint.cli"); py.FS.mkdirTree("/in"); say("Ready. Python and jlc-lint are running locally in this tab.")});
    return ready;
  }
  function setBom(name,bytes){current={name:name.replace(/[^\w.\-]/g,"_"),bytes:bytes};run.disabled=false;$("chosen").textContent=name}
  bom.addEventListener("change",function(){var f=bom.files[0];if(!f)return;f.arrayBuffer().then(function(b){setBom(f.name,new Uint8Array(b))})});
  db.addEventListener("change",function(){var f=db.files[0];if(!f){catalog=null;return}f.arrayBuffer().then(function(b){catalog={name:f.name.replace(/[^\w.\-]/g,"_"),bytes:new Uint8Array(b)}})});
  sample.addEventListener("click",function(){fetch("./sample_bom.csv").then(function(r){return r.arrayBuffer()}).then(function(b){setBom("sample_bom.csv",new Uint8Array(b));go()})});
  run.addEventListener("click",go);
  function go(){
    if(!current) return;
    run.disabled=true; out.textContent="";
    boot().then(function(){
      say("Running jlc-lint…");
      py.FS.writeFile("/in/"+current.name,current.bytes);
      var args=["check","/in/"+current.name,"--format",fmt.value,"--no-color"];
      if(catalog){py.FS.writeFile("/in/"+catalog.name,catalog.bytes);args.push("--db","/in/"+catalog.name)}
      if(gate.value) args.push(gate.value);
      py.globals.set("ARGS",py.toPy(args));
      var r=py.runPython("import io, contextlib\nfrom jlc_lint.cli import main\n_o, _e = io.StringIO(), io.StringIO()\nwith contextlib.redirect_stdout(_o), contextlib.redirect_stderr(_e):\n    try:\n        _c = main(list(ARGS))\n    except SystemExit as _x:\n        _c = _x.code if isinstance(_x.code, int) else 2\n(_c, _o.getvalue(), _e.getvalue())").toJs();
      var code=r[0], text=(r[1]+(r[2]?"\n"+r[2]:"")).replace(/\/in\//g,"");
      out.textContent=text.trim()||"(no output)";
      var meaning={0:"lint ran; nothing tripped the selected gate",1:"lint ran and the BOM failed the selected gate",2:"jlc-lint could not run on this input"};
      say("Exit code "+code+": "+(meaning[code]||"")+".");
    }).catch(function(e){say("Error: "+e.message)}).finally(function(){run.disabled=!current});
  }
})();

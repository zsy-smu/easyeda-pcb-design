"""Offline integration tests for the official CLI wrapper. No local editor required."""
import base64
import contextlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import lceda_cli as cli

TARGET = ["--session", "sid", "--project", "p", "--document", "d", "--type", "pcb"]
DOC = {"uuid": "d", "parentProjectUuid": "p", "documentType": 3, "tabId": "d@p"}
SOURCE = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"d"}|\n{"type":"VIA"}||{"hole":10}|'


class OfficialCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.snapshot = self.folder / "before.json"
        self.receipt = {"action": "source", "status": "COMPLETED", "session": "sid",
                        "active": DOC, "data": {"source": SOURCE}}
        self.snapshot.write_text(json.dumps(self.receipt), encoding="utf-8")

    def test_timeout_never_replays(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("invoke", 1)) as run:
            with self.assertRaises(cli.CliError):
                cli.invoke_cli("exe", ["invoke", "--session", "sid"], code="return '板';", timeout=1)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.kwargs["input"].decode("utf-8"), "return '板';")
            self.assertIn("--code-file", run.call_args.args[0])

    def test_envelope_and_exit_code(self):
        for code, raw in [(1, b'{"ok":true,"value":true}'), (0, b'{"ok":false}'),
                          (0, b'{"ok":true}'), (0, b'null'), (0, b'not json')]:
            proc = subprocess.CompletedProcess([], code, raw, b"")
            with patch.object(subprocess, "run", return_value=proc):
                with self.assertRaises(cli.CliError):
                    cli.invoke_cli("exe", ["doctor"])

    def test_write_flag_and_output_preflight(self):
        path = self.folder / "input.js"
        path.write_text("return {verified: true};", encoding="utf-8")
        base = ["run", *TARGET, "--code-file", str(path), "--baseline", str(self.snapshot)]
        for flags in [[], ["--write", "--out", str(path)]]:
            with contextlib.redirect_stderr(StringIO()), patch.object(cli, "invoke_cli") as send:
                with self.assertRaises(SystemExit):
                    cli.main([*base, *flags])
                send.assert_not_called()
        self.assertEqual(path.read_text(), "return {verified: true};")

    def test_wrong_session_and_tampered_baseline_do_not_invoke(self):
        script = self.folder / "change.js"
        script.write_text("return {verified: true};", encoding="utf-8")
        args = cli.parse_args(["run", *TARGET, "--code-file", str(script), "--write",
                               "--baseline", str(self.snapshot)])
        for invalid in (dict(self.receipt, session="other"),
                        dict(self.receipt, data={"source": SOURCE, "recordsSha256": "wrong"})):
            self.snapshot.write_text(json.dumps(invalid), encoding="utf-8")
            with patch.object(cli, "executable", return_value="exe"), patch.object(
                    cli, "invoke_cli") as send, self.assertRaises(cli.CliError):
                cli.execute(args)
            send.assert_not_called()

    def test_drc_failure_is_not_cli_success(self):
        out = self.folder / "drc.json"
        value = {"active": DOC, "data": {"passed": False, "detail": {"totalCount": 2}}}
        with patch.object(cli, "executable", return_value="exe"), patch.object(
                cli, "invoke_cli", return_value=value), contextlib.redirect_stdout(StringIO()):
            self.assertEqual(cli.main(["drc", *TARGET, "--out", str(out)]), 1)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["data"]["detail"]["totalCount"], 2)

    def test_source_header_and_receipt_are_bound_to_target(self):
        args = cli.parse_args(["source", *TARGET])
        valid = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"d"}|' + "\n"
        for wrong in (valid.replace('"d"', '"other"'), valid.replace("PCB", "SCH_PAGE"), "", "bad"):
            with self.assertRaises(cli.CliError):
                cli.verify_source(wrong, args)
        cli.verify_source(valid, args)
        result = {"active": dict(DOC, parentProjectUuid="other"), "data": {"source": valid}}
        with patch.object(cli, "executable", return_value="exe"), patch.object(
                cli, "invoke_cli", return_value=result), self.assertRaises(cli.CliError):
            cli.execute(args)

    def test_gerber_receipt_checks_bytes_and_refuses_overwrite(self):
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Gerber_TopLayer.GTL", b"abc")
        content = buffer.getvalue()
        path = self.folder / "board.zip"
        for invalid in [b"", b"invalid", content.replace(b"abc", b"xxx")]:
            with self.assertRaises(cli.CliError):
                cli.save_gerber({"size": len(invalid), "base64": base64.b64encode(invalid)}, path)
            self.assertFalse(path.exists())
        data = {"size": len(content), "base64": base64.b64encode(content)}
        with self.assertRaises(cli.CliError):
            cli.save_gerber(dict(data, size=len(content) + 1), path)
        self.assertEqual(cli.save_gerber(data, path)["entries"], ["Gerber_TopLayer.GTL"])
        self.assertEqual(content, path.read_bytes())
        with self.assertRaises(FileExistsError):
            cli.save_gerber(data, path)

    @unittest.skipUnless(shutil.which("node"), "Node required to test the editor-side guard")
    def test_real_invocation_body_against_mock_editor(self):
        script = self.folder / "change.js"
        script.write_text("await checkTarget(); return eda.change();", encoding="utf-8")
        code = cli.make_code(cli.parse_args(["run", *TARGET, "--write", "--code-file", str(script),
                                             "--baseline", str(self.snapshot)]))
        # Run the generated async body, including both identity barriers, in a mock editor.
        harness = """
const assert = require('node:assert/strict');
if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;
const source = JSON.parse(process.argv[1]);
const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
const invoke = new AsyncFunction('eda', require('node:fs').readFileSync(0, 'utf8'));
async function run() {
    let doc = {parentProjectUuid: 'p', uuid: 'd', documentType: 3, tabId: 'd@p'};
    let changes = 0;
    const editor = {
        sys_FileManager: {getDocumentSource: async () => source},
        dmt_Project: {waitForReady: async () => true, getCurrentProjectInfo: async () => ({uuid:'p'})},
        dmt_SelectControl: {getCurrentDocumentInfo: async () => ({...doc})},
        dmt_EditorControl: {waitForDocumentReady: async () => true},
        change() { changes++; return {verified:true}; },
    };
    const initial = {...doc};
    for (const wrong of [{parentProjectUuid:'q'}, {uuid:'other'}, {documentType:1}, {tabId:''}]) {
        doc = {...initial, ...wrong};
        await assert.rejects(invoke(editor));
    }
    assert.equal(changes, 0);
    doc = {...initial};
    editor.sys_FileManager.getDocumentSource = async () => source.replace('"hole":10', '"hole":12');
    await assert.rejects(invoke(editor), /changed since baseline/);
    assert.equal(changes, 0);
    editor.sys_FileManager.getDocumentSource = async () => source.replace('"uuid":', '"version":"2","uuid":');
    assert.equal((await invoke(editor)).data.verified, true);
    assert.equal(changes, 1);
    editor.change = () => ({verified:true, results:[{success:false}]});
    await assert.rejects(invoke(editor));
    editor.change = () => { doc.tabId = 'another'; changes++; return {verified:true}; };
    await assert.rejects(invoke(editor));
    assert.equal(changes, 2);
}
run().catch(error => {console.error(error); process.exitCode = 1;});
"""
        proc = subprocess.run(["node", "-e", harness, json.dumps(SOURCE)], input=code.encode("utf-8"),
                              capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()

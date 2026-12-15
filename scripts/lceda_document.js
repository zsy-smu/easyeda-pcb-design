// Async function body for the official CLI. The Python launcher provides target and userAction.
const { action, project, document: documentId, docType } = target;
const current = () => eda.dmt_SelectControl.getCurrentDocumentInfo();

function items(value) {
    if (!value) return [];
    return Array.isArray(value) ? value : [value];
}

function documents(info) {
    const output = [];
    for (const board of items(info?.data)) {
        for (const pcb of items(board.pcb)) {
            output.push({ board: board.name, type: 3, name: pcb.name, uuid: pcb.uuid });
        }
        for (const schematic of items(board.schematic)) {
            for (const page of items(schematic.page)) {
                output.push({ board: board.name, type: 1, schematic: schematic.name,
                              name: page.name, uuid: page.uuid });
            }
        }
    }
    return output;
}

async function assertTarget(tabId) {
    const doc = await current();
    if (!doc?.tabId || doc.parentProjectUuid !== project || doc.uuid !== documentId ||
        doc.documentType !== docType || (tabId && doc.tabId !== tabId)) {
        throw new Error("Active project, document, type or tab changed. Inspect state before retrying.");
    }
    return doc;
}

async function verifyBaseline(doc) {
    if (doc.tabId !== target.expectedTab) throw new Error("Tab changed since baseline");
    const source = await eda.sys_FileManager.getDocumentSource();
    if (!source?.includes("\n")) throw new Error("Missing source for baseline comparison");
    const first = source.slice(0, source.indexOf("\n")).trimEnd();
    const [header, payload] = first.split("||");
    const info = JSON.parse(payload.replace(/\|$/, ""));
    const expected = docType === 3 ? "PCB" : "SCH_PAGE";
    if (JSON.parse(header).type !== "DOCHEAD" || info.uuid !== documentId || info.docType !== expected) {
        throw new Error("Source identity changed");
    }
    const records = source.slice(source.indexOf("\n") + 1);
    const bytes = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(records));
    const digest = Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
    if (digest !== target.recordsSha256) throw new Error("Document changed since baseline");
    await assertTarget(doc.tabId);
}

async function perform(doc) {
    switch (action) {
        case "select":
            return { ready: true };
        case "source": {
            const source = await eda.sys_FileManager.getDocumentSource();
            if (typeof source !== "string" || !source.trim()) throw new Error("No document source");
            return { source };
        }
        case "drc": {
            const drc = docType === 3 ? eda.pcb_Drc : eda.sch_Drc;
            if (docType === 1 && typeof eda.sch_Document.waitForAllDocsConsistent === "function") {
                const ready = await eda.sch_Document.waitForAllDocsConsistent();
                if (ready === false) throw new Error("Schematic rebuild incomplete");
                await assertTarget(doc.tabId);
            }
            const passed = await drc.check(true, false, false);
            if (typeof passed !== "boolean") throw new Error("Unexpected DRC result");
            if (passed) return { passed };
            await assertTarget(doc.tabId);
            const detail = docType === 3 && typeof drc.checkDetailed === "function"
                ? await drc.checkDetailed()
                : await drc.check(true, false, true);
            if (!detail || detail.failedItems > 0) throw new Error("Incomplete DRC details");
            return { passed, detail };
        }
        case "gerber": {
            if (docType !== 3) throw new Error("Expected PCB");
            const file = await eda.pcb_ManufactureData.getGerberFile("Gerber");
            if (!file?.size) throw new Error("Empty Gerber export");
            const bytes = new Uint8Array(await file.arrayBuffer());
            const chunks = [];
            for (let start = 0; start < bytes.length; start += 16384) {
                chunks.push(String.fromCharCode(...bytes.subarray(start, start + 16384)));
            }
            return { size: file.size, base64: btoa(chunks.join("")) };
        }
        case "run": {
            // This is a trusted script, not a sandbox. Require a deliberate readback result.
            await verifyBaseline(doc);
            const result = await userAction(() => assertTarget(doc.tabId));
            if (result?.verified !== true || result.success === false || result.ok === false ||
                result.failed > 0 || result.results?.some(item => item?.success === false)) {
                throw new Error("Script returned no verified result or partial failure. Inspect before retry.");
            }
            return result;
        }
        default:
            throw new Error("Unsupported operation");
    }
}

if (action === "probe") {
    const info = await eda.dmt_Project.getCurrentProjectInfo();
    return {
        version: await eda.sys_Environment.getEditorCurrentVersion(),
        projectUuid: info?.uuid ?? null, name: info?.name ?? null,
        documents: documents(info), active: (await current()) ?? null,
    };
}

if (!(await eda.dmt_Project.waitForReady(project))) throw new Error("Project not ready");
const info = await eda.dmt_Project.getCurrentProjectInfo();
if (info?.uuid !== project) throw new Error("Wrong project");
if (action === "select") {
    if (!documents(info).some(item => item.uuid === documentId && item.type === docType)) {
        throw new Error("Requested page or PCB missing from the project tree");
    }
}
const tabId = action === "select"
    ? await eda.dmt_EditorControl.openDocument(documentId)
    : (await assertTarget()).tabId;
if (!tabId || !(await eda.dmt_EditorControl.waitForDocumentReady(tabId))) {
    throw new Error("Document not ready");
}
const active = await assertTarget(tabId);
const data = await perform(active);
await assertTarget(tabId);
return { active, data };

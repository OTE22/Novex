"""Publish Novex syntax diagnostics for open editor buffers over LSP standard I/O."""
import asyncio
from urllib.parse import unquote

from lsprotocol import types
from pygls.lsp.server import LanguageServer
from pygls.workspace.position_codec import ServerTextPosition

from .syntax import check_syntax, diagnostic


def main():
    server = LanguageServer("novex-syntax", "0.1.0")

    @server.feature(types.TEXT_DOCUMENT_DID_OPEN)
    @server.feature(types.TEXT_DOCUMENT_DID_CHANGE)
    async def analyze(params):
        uri = params.text_document.uri
        key = unquote(uri)
        doc = server.workspace.text_documents.get(key)
        version = params.text_document.version
        # Coalesce rapid edits and discard checks that finish after a change or close.
        await asyncio.sleep(0.1)
        if doc is None or server.workspace.text_documents.get(key) is not doc or doc.version != version:
            return
        report = await asyncio.to_thread(check_syntax, doc.path, doc.source, doc.language_id)
        if server.workspace.text_documents.get(key) is not doc or doc.version != version:
            return
        items = report.get("diagnostics", [])
        severity = types.DiagnosticSeverity.Error
        if report["status"] == "unavailable":
            items = [diagnostic(report["reason"])]
            severity = types.DiagnosticSeverity.Warning
        diagnostics = []
        for item in items:
            start = ServerTextPosition(item["line"] - 1, item["column"] - 1)
            end = ServerTextPosition(item["end_line"] - 1, item["end_column"] - 1)
            location = types.Range(doc.position_to_client_units(start), doc.position_to_client_units(end))
            diagnostics.append(types.Diagnostic(location, item["message"], severity=severity, source="novex"))
        server.text_document_publish_diagnostics(types.PublishDiagnosticsParams(uri, diagnostics, version))

    @server.feature(types.TEXT_DOCUMENT_DID_CLOSE)
    def clear(params: types.DidCloseTextDocumentParams):
        server.text_document_publish_diagnostics(types.PublishDiagnosticsParams(params.text_document.uri, []))

    server.start_io()


if __name__ == "__main__":
    main()

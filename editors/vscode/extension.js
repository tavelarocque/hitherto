"use strict";

const vscode = require("vscode");
const { LanguageClient, TransportKind } = require("vscode-languageclient/node");

let client;

function activate(context) {
  const cfg = vscode.workspace.getConfiguration("hitherto");
  if (!cfg.get("enable", true)) {
    return;
  }

  const command = cfg.get("command", "hitherto");
  const baseArgs = cfg.get("args", ["--lsp"]);
  const args = Array.isArray(baseArgs) ? [...baseArgs] : ["--lsp"];
  if (cfg.get("ignoreLabels", false) && !args.includes("--ignore-labels")) {
    args.push("--ignore-labels");
  }

  const serverOptions = {
    command,
    args,
    transport: TransportKind.stdio,
  };

  const clientOptions = {
    documentSelector: [
      { scheme: "file", language: "python" },
      { scheme: "file", language: "hitherto" },
    ],
  };

  client = new LanguageClient(
    "hitherto",
    "Hitherto Look-Ahead Linter",
    serverOptions,
    clientOptions
  );

  client.start();
  context.subscriptions.push({
    dispose: () => {
      if (client) {
        return client.stop();
      }
      return undefined;
    },
  });
}

function deactivate() {
  if (!client) {
    return undefined;
  }
  return client.stop();
}

module.exports = { activate, deactivate };

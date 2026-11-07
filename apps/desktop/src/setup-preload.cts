import { contextBridge, ipcRenderer } from "electron";

// This preload also lives on the screening window; expose nothing to its remote page.
if (location.protocol === "file:" && location.pathname.endsWith("/setup.html")) {
  contextBridge.exposeInMainWorld("investboxSetup", {
    status: () => ipcRenderer.invoke("investbox:setup-status"),
    start: () => ipcRenderer.invoke("investbox:setup-start"),
    save: (token: string) => ipcRenderer.invoke("investbox:setup-save", token),
    test: (token: string) => ipcRenderer.invoke("investbox:setup-test", token),
    offline: () => ipcRenderer.invoke("investbox:setup-offline"),
    finish: () => ipcRenderer.invoke("investbox:setup-finish"),
    retry: (action?: string) => ipcRenderer.invoke("investbox:setup-retry", action),
    onStatus: (callback: (status: unknown) => void) => {
      ipcRenderer.on("investbox:setup-status", (_event, value) => callback(value));
    },
  });
}

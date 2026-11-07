import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("investboxUpdates", {
  status: () => ipcRenderer.invoke("investbox:update-status"),
  check: () => ipcRenderer.invoke("investbox:update-check"),
  saveToken: (token: string) => ipcRenderer.invoke("investbox:token-save", token),
  clearToken: () => ipcRenderer.invoke("investbox:token-clear"),
  testToken: () => ipcRenderer.invoke("investbox:token-test"),
  onStatus: (callback: (status: unknown) => void) => {
    const listener = (_event: unknown, status: unknown) => callback(status);
    ipcRenderer.on("investbox:update-status", listener);
    return () => ipcRenderer.removeListener("investbox:update-status", listener);
  },
});

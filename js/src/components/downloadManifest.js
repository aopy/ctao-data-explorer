import { authClient } from "../apiClients";

export async function createDownload(basketId) {
  const response = await authClient.post("/downloads", { basket_id: basketId });
  return response.data;
}

export async function saveManifest(downloadId) {
  const response = await authClient.get(`/downloads/${downloadId}/manifest`, {
    params: { format: "ndjson" }, responseType: "text",
  });
  const filename = `ctao-download-${downloadId}.ndjson`;
  const url = window.URL.createObjectURL(new Blob([response.data], { type: "application/x-ndjson" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => window.URL.revokeObjectURL(url), 1000);
  return filename;
}

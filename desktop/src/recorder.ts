// Recall.ai Desktop Recording SDK integration (scaffold).
//
// Hosts the SDK and attaches { workspace_id, user_id } metadata to each recording so the
// backend can map the resulting transcript.done webhook back to the right workspace/user.
// The exact SDK surface is marked TODO — wire against the current @recallai/desktop-sdk
// docs at build time. No transcription/resolution/storage happens here.

export type RecorderConfig = {
  apiBaseUrl: string; // our backend, e.g. https://api.example.com
  workspaceId: string;
  userId: string;
};

// Mint a short-lived Recall upload token from our backend. The backend calls Recall with
// the secret API key and attaches our metadata; the client never sees the raw key.
async function fetchUploadToken(cfg: RecorderConfig): Promise<string> {
  // TODO: implement POST {apiBaseUrl}/api/recall/upload-token returning { token }.
  const res = await fetch(`${cfg.apiBaseUrl}/api/recall/upload-token`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ workspace_id: cfg.workspaceId, user_id: cfg.userId }),
  });
  if (!res.ok) throw new Error(`upload-token failed: ${res.status}`);
  const data = await res.json();
  return data.token as string;
}

export async function startRecording(cfg: RecorderConfig): Promise<void> {
  const uploadToken = await fetchUploadToken(cfg);

  // TODO: initialize and start the Recall Desktop SDK with `uploadToken`, and attach
  // recording metadata so it is echoed back on the webhook:
  //
  //   import { RecallAiSdk } from "@recallai/desktop-sdk";
  //   await RecallAiSdk.init({ uploadToken });
  //   await RecallAiSdk.startRecording({
  //     metadata: { workspace_id: cfg.workspaceId, user_id: cfg.userId },
  //   });
  //
  void uploadToken;
}

export async function stopRecording(): Promise<void> {
  // TODO: await RecallAiSdk.stopRecording();
  // Upload + transcription proceed asynchronously; the backend takes over from the
  // sdk_upload.complete / transcript.done webhooks.
}

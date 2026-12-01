import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import BasketDownloadButton from "./BasketDownloadButton";
import { createDownload, saveManifest } from "./downloadManifest";

jest.mock("./downloadManifest", () => ({ createDownload: jest.fn(), saveManifest: jest.fn() }));
let feedbackTarget;
beforeEach(() => {
  jest.clearAllMocks();
  feedbackTarget = document.createElement("div");
  document.body.appendChild(feedbackTarget);
});
afterEach(() => feedbackTarget.remove());

test("empty basket disables creation", () => {
  render(<BasketDownloadButton basketId={7} feedbackTarget={feedbackTarget} items={[]} />);
  expect(screen.getByRole("button")).toBeDisabled();
});

test("creates a snapshot before saving a credential-free manifest", async () => {
  createDownload.mockResolvedValue({ download_id: "a123", file_count: 2,
    known_size_bytes: 42, unknown_size_count: 1, included: [], excluded: [{ obs_id: "denied" }] });
  saveManifest.mockResolvedValue("ctao-download-a123.ndjson");
  render(<BasketDownloadButton basketId={7} feedbackTarget={feedbackTarget} items={[{ obs_id: 1 }]} />);
  await userEvent.click(screen.getByRole("button", { name: "Create download" }));
  expect(createDownload).toHaveBeenCalledWith(7);
  expect(await screen.findByRole("button", { name: "Save manifest" })).toBeEnabled();
  expect(saveManifest).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Save manifest" }));
  expect(await screen.findByText("Saved ctao-download-a123.ndjson")).toBeInTheDocument();
  expect(screen.getByText(/sdc-download ctao-download-a123.ndjson/)).toBeInTheDocument();
  expect(screen.queryByText(/temporary credentials/)).not.toBeInTheDocument();
});

test("authentication errors leave a retryable button", async () => {
  createDownload.mockRejectedValue({ response: { status: 401 } });
  render(<BasketDownloadButton basketId={7} feedbackTarget={feedbackTarget} items={[{ obs_id: 1 }]} />);
  await userEvent.click(screen.getByRole("button"));
  expect(await screen.findByRole("alert")).toHaveTextContent("sign in again");
  expect(screen.getByRole("button")).toBeEnabled();
  expect(saveManifest).not.toHaveBeenCalled();
});

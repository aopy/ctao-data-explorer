import React, { useRef, useState } from "react";
import PropTypes from "prop-types";
import { createPortal } from "react-dom";
import { createDownload, saveManifest } from "./downloadManifest";

export default function BasketDownloadButton({ basketId, items, feedbackTarget }) {
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [result, setResult] = useState(null);
  const [filename, setFilename] = useState("");
  const [error, setError] = useState("");

  async function run(action) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(err.response?.status === 401 ? "Please sign in again."
        : "Could not prepare this download. Please try again.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  const feedback = (
    <div className="border-top px-3 py-2 small">
      {error && <div role="alert" className="alert alert-danger py-2">{error}</div>}
      {result ? <div className="alert alert-info mb-1">
        <div role="status" className="fw-semibold mb-2">
          Download ready: {result.file_count} files; {result.excluded.length} unavailable.
        </div>
        <p>{result.known_size_bytes.toLocaleString()} bytes with known size;
          {" "}{result.unknown_size_count} files have no exact size recorded.</p>
        <details className="mb-2"><summary>Included and unavailable files</summary>
          <ul>{result.included.map(item => <li key={item.file_id}>{item.filename}</li>)}</ul>
          {!!result.excluded.length && <ul>{result.excluded.map((item, index) =>
            <li key={index}>Observation {item.obs_id}: unavailable</li>)}</ul>}
        </details>
        <button type="button" disabled={busy} className="btn btn-sm btn-primary mb-2"
          onClick={() => run(async () => setFilename(await saveManifest(result.download_id)))}>
          Save manifest
        </button>
        {filename && <div role="status">Saved {filename}</div>}
        <p className="mb-1">Install the download package (Python 3.12+), then run:</p>
        <pre className="bg-body border rounded p-2 overflow-auto"><code>
          {`pip install ctao-sdc-download\nsdc-download ${filename || `ctao-download-${result.download_id}.ndjson`} --output-dir ./ctao-data`}
        </code></pre>
        <p className="mb-0">The manifest contains no credentials. Sign in when the package asks.
          Downloads run up to 5 files at once; use <code>--jobs 1</code> for sequential downloads.
          Create a new download if this one expires after inactivity.</p>
      </div> : <details className="text-muted">
        <summary>About bulk downloads</summary>
        <p className="mt-2 mb-0">Create a fixed list of files from this basket and save its manifest.
          Use the separately installed sdc-download package to sign in and download the files.</p>
      </details>}
    </div>
  );
  return <>
    <button type="button" className="btn btn-sm btn-outline-primary text-nowrap"
      disabled={busy || !items.length || !basketId}
      onClick={() => run(async () => { setResult(null); setFilename(""); setResult(await createDownload(basketId)); })}>
      {busy ? "Preparing…" : "Create download"}
    </button>
    {feedbackTarget ? createPortal(feedback, feedbackTarget) : feedback}
  </>;
}
BasketDownloadButton.propTypes = {
  basketId: PropTypes.number.isRequired,
  items: PropTypes.array.isRequired,
  feedbackTarget: PropTypes.instanceOf(Element),
};

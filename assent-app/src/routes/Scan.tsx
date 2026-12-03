import { useCallback, useEffect, useRef, useState } from "react";
import CornerEditor from "../components/CornerEditor";
import StampFieldOverlay from "../components/StampFieldOverlay";
import type { FieldLocation } from "../lib/etch";
import { sha256, toArrayBuffer } from "../lib/hash";
import { downloadBytes } from "../lib/pdf";
import { verifyPath } from "../lib/routing";
import {
  ENGINE_VERSION,
  FinalizeError,
  finalizeErrorMessage,
  finalizeScan,
  type FinalizeProgress,
  type ScanManifest,
} from "../lib/scan/assemble";
import type { Box } from "../lib/scan/checks";
import { pagePt, resolveStamp, type ManualStamp } from "../lib/scan/stamp";
import { decodePhoto, detect, encodeJpeg, previewUrl, process, ScanError } from "../lib/scan/client";
import { orderQuad, type Quad } from "../lib/scan/geometry";
import type { Rgba } from "../lib/scan/raster";
import { chooseSendMethod, scanFilename, zipOriginals } from "../lib/scan/send";

type Stage = "capture" | "corners" | "processing" | "preview" | "review" | "finalizing" | "done";
type Turns = 0 | 1 | 2 | 3;

interface ScanPageEntry {
  key: string;
  photoName: string;
  photoBytes: Uint8Array;
  photoSha: string;
  jpeg: Uint8Array;
  orientation: "portrait" | "landscape";
  previewUrl: string;
  pageW: number;
  pageH: number;
  emptyHighlights: Box[];
  stampSpot: FieldLocation | null;
  /** Kept so the page can be re-rotated after Confirm without a new photo. */
  quad: Quad;
  turns: Turns;
}

interface Current {
  file: File;
  photo: Rgba;
  photoUrl: string;
  quad: Quad;
  confident: boolean;
  turns: Turns;
  /** Index of the page being retaken, or null for a new page. */
  replaces: number | null;
}

interface Done {
  documentId: string;
  bytes: Uint8Array;
  file: File;
}

export default function Scan() {
  const [stage, setStage] = useState<Stage>("capture");
  const [pages, setPages] = useState<ScanPageEntry[]>([]);
  const [current, setCurrent] = useState<Current | null>(null);
  const [lastProcessed, setLastProcessed] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [manualStamp, setManualStamp] = useState<ManualStamp | undefined>(undefined);
  // Set once `scanned` is on the chain but `finalized` failed; any page edit voids it.
  const [progress, setProgress] = useState<FinalizeProgress | undefined>(undefined);
  useEffect(() => setProgress(undefined), [pages]);
  const [done, setDone] = useState<Done | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const replacesRef = useRef<number | null>(null);

  // Free object URLs when the page unmounts.
  const urls = useRef<string[]>([]);
  useEffect(() => () => urls.current.forEach((u) => URL.revokeObjectURL(u)), []);
  const track = (u: string) => (urls.current.push(u), u);

  const pickPhoto = (replaces: number | null) => {
    replacesRef.current = replaces;
    setError(null);
    inputRef.current?.click();
  };

  const onFile = useCallback(async (file: File) => {
    setError(null);
    setStage("processing");
    try {
      const photo = await decodePhoto(file);
      const { quad, confident } = await detect(photo);
      setCurrent({
        file, photo, quad, confident, turns: 0,
        photoUrl: track(URL.createObjectURL(file)),
        replaces: replacesRef.current,
      });
      setStage("corners");
    } catch (e) {
      setError(e instanceof ScanError ? e.message : "Something went wrong reading this photo. Try again.");
      setStage(pages.length ? "review" : "capture");
    }
  }, [pages.length]);

  const processCurrent = async () => {
    if (!current) return;
    setStage("processing");
    try {
      const quad = orderQuad(current.quad);
      const res = await process(current.photo, quad, current.turns);
      const photoBytes = new Uint8Array(await current.file.arrayBuffer());
      const entry: ScanPageEntry = {
        quad,
        turns: current.turns,
        key: `${Date.now()}-${Math.random()}`,
        photoName: current.file.name || "photo.jpg",
        photoBytes,
        photoSha: await sha256(photoBytes),
        jpeg: await encodeJpeg(res.page),
        orientation: res.orientation,
        previewUrl: track(await previewUrl(res.page)),
        pageW: res.page.w,
        pageH: res.page.h,
        emptyHighlights: res.emptyHighlights,
        stampSpot: res.stampSpot,
      };
      setPages((prev) => {
        const next = [...prev];
        if (current.replaces !== null) next[current.replaces] = entry;
        else next.push(entry);
        return next;
      });
      setLastProcessed(current.replaces ?? pages.length);
      setCurrent(null);
      setStage("preview");
    } catch (e) {
      setError(
        e instanceof Error && /degenerate/.test(e.message)
          ? "Those corners don't make a page shape. Drag each corner to a corner of the page."
          : e instanceof Error ? e.message : String(e),
      );
      setStage("corners");
    }
  };

  /** Turn an already-confirmed page a quarter turn clockwise, from its kept photo. */
  const rotatePage = async (index: number) => {
    const p = pages[index];
    if (!p) return;
    const back = stage;
    setStage("processing");
    try {
      const photo = await decodePhoto(new File([toArrayBuffer(p.photoBytes)], p.photoName));
      const turns = ((p.turns + 1) % 4) as Turns;
      const res = await process(photo, p.quad, turns);
      const entry: ScanPageEntry = {
        ...p,
        key: `${Date.now()}-${Math.random()}`,
        turns,
        jpeg: await encodeJpeg(res.page),
        orientation: res.orientation,
        previewUrl: track(await previewUrl(res.page)),
        pageW: res.page.w,
        pageH: res.page.h,
        emptyHighlights: res.emptyHighlights,
        stampSpot: res.stampSpot,
      };
      URL.revokeObjectURL(p.previewUrl);
      setPages((prev) => prev.map((q, i) => (i === index ? entry : q)));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    setStage(back);
  };

  const lastPage = pages[pages.length - 1];
  const stamp = resolveStamp({
    lastKey: lastPage?.key,
    lastSpot: lastPage?.stampSpot ?? null,
    orientation: lastPage?.orientation ?? "portrait",
    pageCount: pages.length,
    manual: manualStamp,
  });

  const finalize = async () => {
    setStage("finalizing");
    setError(null);
    const manifest: ScanManifest = {
      schema: "etch.scan-manifest/1",
      engine: ENGINE_VERSION,
      page_count: pages.length,
      photos: pages.map((p) => ({ sha256: p.photoSha })),
      checks: pages.map((p, i) => ({ page: i + 1, empty_highlights: p.emptyHighlights.length })),
    };
    try {
      const res = await finalizeScan({
        pages: pages.map((p) => ({ jpeg: p.jpeg, orientation: p.orientation })),
        manifest,
        stamp,
        origin: window.location.origin,
        progress,
      });
      const file = new File([toArrayBuffer(res.finalBytes)], scanFilename(new Date()), { type: "application/pdf" });
      setDone({ documentId: res.documentId, bytes: res.finalBytes, file });
      setStage("done");
    } catch (e) {
      if (e instanceof FinalizeError && e.progress) setProgress(e.progress);
      setError(finalizeErrorMessage(e));
      setStage("review");
    }
  };

  const move = (i: number, d: -1 | 1) =>
    setPages((prev) => {
      const next = [...prev];
      const j = i + d;
      if (j < 0 || j >= next.length) return prev;
      [next[i], next[j]] = [next[j], next[i]];
      return next;
    });

  const warnings = pages.reduce((n, p) => n + p.emptyHighlights.length, 0);
  const shown = lastProcessed !== null ? pages[lastProcessed] : undefined;

  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 py-10">
      <input
        ref={inputRef}
        type="file"
        accept="image/*"
        capture="environment"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (f) void onFile(f);
        }}
      />

      {error && <div className="card border-danger/40 bg-danger/10 p-4 text-sm text-danger mb-6">{error}</div>}

      {stage === "capture" && (
        <div className="text-center">
          <h1 className="text-3xl sm:text-4xl font-bold tracking-tight mb-3">Send a paper form, clean.</h1>
          <p className="text-text-dim max-w-xl mx-auto mb-8">
            Take a photo of each page you filled in. We straighten it, clean it up, check for highlighted spots
            you may have missed, and give you one PDF to email back. Your photos never leave this device.
          </p>
          <button className="btn-primary text-lg px-6 py-3" onClick={() => pickPhoto(null)}>
            Take a photo of page 1
          </button>
        </div>
      )}

      {stage === "processing" && <div className="min-h-[50vh] flex items-center justify-center text-text-dim">Working on it…</div>}

      {stage === "corners" && current && (
        <div>
          <h2 className="text-xl font-semibold mb-1">
            {current.replaces !== null ? `Retake page ${current.replaces + 1}` : `Page ${pages.length + 1}`}
          </h2>
          <p className="text-sm text-text-dim mb-4">
            {current.confident
              ? "Check the outline matches the page."
              : "Drag the corners to the edges of the page."}
            {current.turns ? ` Rotated ${current.turns * 90}°.` : ""}
          </p>
          <CornerEditor
            imageUrl={current.photoUrl}
            photoW={current.photo.w}
            photoH={current.photo.h}
            quad={current.quad}
            onChange={(quad) => setCurrent({ ...current, quad })}
          />
          <div className="flex flex-wrap gap-3 justify-center mt-5">
            <button className="btn-secondary" onClick={() => setCurrent({ ...current, turns: ((current.turns + 1) % 4) as Turns })}>
              Rotate
            </button>
            <button
              className="btn-secondary"
              onClick={() =>
                setCurrent({
                  ...current,
                  quad: [
                    { x: 0, y: 0 },
                    { x: current.photo.w, y: 0 },
                    { x: current.photo.w, y: current.photo.h },
                    { x: 0, y: current.photo.h },
                  ],
                })
              }
            >
              Use whole photo
            </button>
            <button className="btn-secondary" onClick={() => pickPhoto(current.replaces)}>
              Retake
            </button>
            <button className="btn-primary" onClick={() => void processCurrent()}>
              Confirm
            </button>
          </div>
        </div>
      )}

      {stage === "preview" && shown && (
        <div>
          <h2 className="text-xl font-semibold mb-4">Page {lastProcessed! + 1} of {pages.length}</h2>
          <PagePreview page={shown} />
          {shown.emptyHighlights.length > 0 && (
            <div className="card border-accent/40 bg-accent/5 p-4 text-sm mt-4">
              ⚠ {shown.emptyHighlights.length} highlighted spot{shown.emptyHighlights.length === 1 ? "" : "s"} look
              {shown.emptyHighlights.length === 1 ? "s" : ""} empty.
            </div>
          )}
          <div className="flex flex-wrap gap-3 justify-center mt-5">
            <button className="btn-secondary" onClick={() => void rotatePage(lastProcessed!)}>
              Rotate
            </button>
            <button className="btn-secondary" onClick={() => pickPhoto(lastProcessed)}>
              Retake this page
            </button>
            <button className="btn-secondary" onClick={() => pickPhoto(null)}>
              Add another page
            </button>
            <button className="btn-primary" onClick={() => setStage("review")}>
              {shown.emptyHighlights.length ? "It's fine, continue" : "Done"}
            </button>
          </div>
        </div>
      )}

      {(stage === "review" || stage === "finalizing") && (
        <div>
          <h2 className="text-xl font-semibold mb-4">Review {pages.length} page{pages.length === 1 ? "" : "s"}</h2>
          <ol className="grid grid-cols-2 sm:grid-cols-3 gap-4">
            {pages.map((p, i) => (
              <li key={p.key} className="card p-2">
                <img src={p.previewUrl} alt={`Page ${i + 1}`} className="w-full bg-white" />
                <div className="text-xs mt-2 flex items-center justify-between gap-1">
                  <span>Page {i + 1}</span>
                  {p.emptyHighlights.length > 0 && <span className="text-accent">⚠ {p.emptyHighlights.length} empty</span>}
                </div>
                <div className="flex gap-1 mt-2 text-xs">
                  <button className="btn-secondary px-2 py-1" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up">↑</button>
                  <button className="btn-secondary px-2 py-1" disabled={i === pages.length - 1} onClick={() => move(i, 1)} aria-label="Move down">↓</button>
                  <button className="btn-secondary px-2 py-1" onClick={() => void rotatePage(i)} aria-label="Rotate">⟳</button>
                  <button className="btn-secondary px-2 py-1" onClick={() => pickPhoto(i)}>Retake</button>
                  <button className="btn-secondary px-2 py-1" onClick={() => setPages(pages.filter((_, j) => j !== i))}>Delete</button>
                </div>
              </li>
            ))}
          </ol>

          {lastPage && !lastPage.stampSpot && (
            <div className="mt-8">
              <h3 className="text-sm font-semibold mb-1">Verification stamp</h3>
              <p className="text-xs text-text-dim mb-3">
                There's no blank space big enough on the last page. Drag the stamp somewhere it won't cover writing,
                or remove it.
              </p>
              <PagePreview page={lastPage}>
                {(w, h) =>
                  stamp && (
                    <StampFieldOverlay
                      field={stamp}
                      pageWidthPx={w}
                      pageHeightPx={h}
                      pageWidthPt={pagePt(lastPage.orientation).w}
                      pageHeightPt={pagePt(lastPage.orientation).h}
                      editable
                      verifyUrl={`${window.location.origin}/verify/…`}
                      onChange={(r) => setManualStamp({ key: lastPage.key, rect: r })}
                      onRemove={() => setManualStamp({ key: lastPage.key, rect: null })}
                    />
                  )
                }
              </PagePreview>
            </div>
          )}

          {warnings > 0 && (
            <div className="card border-accent/40 bg-accent/5 p-4 text-sm mt-6">
              ⚠ {warnings} highlighted spot{warnings === 1 ? "" : "s"} look{warnings === 1 ? "s" : ""} empty. You can
              still send it.
            </div>
          )}

          <div className="flex flex-wrap gap-3 justify-center mt-6">
            <button className="btn-secondary" onClick={() => pickPhoto(null)} disabled={stage === "finalizing"}>
              Add a page
            </button>
            <button
              className="btn-primary disabled:opacity-40"
              disabled={!pages.length || stage === "finalizing"}
              onClick={() => void finalize()}
            >
              {stage === "finalizing" ? "Making your PDF…" : "Make PDF"}
            </button>
          </div>
        </div>
      )}

      {stage === "done" && done && (
        <DoneScreen done={done} pages={pages} />
      )}
    </div>
  );
}

function PagePreview({
  page,
  children,
}: {
  page: ScanPageEntry;
  children?: (w: number, h: number) => React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return (
    <div ref={ref} className="relative mx-auto bg-white" style={{ aspectRatio: `${page.pageW} / ${page.pageH}`, maxHeight: "70vh" }}>
      <img src={page.previewUrl} alt="Cleaned page" className="absolute inset-0 w-full h-full" />
      {page.emptyHighlights.map((b, i) => (
        <div
          key={i}
          className="absolute border-2 border-accent rounded"
          style={{
            left: `${(b.x / page.pageW) * 100}%`,
            top: `${(b.y / page.pageH) * 100}%`,
            width: `${(b.w / page.pageW) * 100}%`,
            height: `${(b.h / page.pageH) * 100}%`,
          }}
        />
      ))}
      {children && size.w > 0 && children(size.w, size.h)}
    </div>
  );
}

function DoneScreen({ done, pages }: { done: Done; pages: ScanPageEntry[] }) {
  const verifyUrl = `${window.location.origin}${verifyPath(done.documentId)}`;
  const method = chooseSendMethod(typeof navigator === "undefined" ? undefined : navigator, done.file);
  const [shareError, setShareError] = useState<string | null>(null);

  const share = async () => {
    try {
      await navigator.share({ files: [done.file], title: done.file.name, text: `Verify: ${verifyUrl}` });
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      setShareError("Sharing didn't work here. Download the PDF and attach it to your email instead.");
    }
  };

  const saveOriginals = () => {
    const zip = zipOriginals(
      pages.map((p, i) => ({ name: `page-${i + 1}-${p.photoName.replace(/[^\w.-]/g, "_")}`, bytes: p.photoBytes })),
    );
    downloadBytes(zip, done.file.name.replace(/\.pdf$/, " - original photos.zip"), "application/zip");
  };

  return (
    <div className="text-center">
      <h2 className="text-2xl font-semibold mb-2">Your PDF is ready</h2>
      <p className="text-sm text-text-dim mb-6">
        {pages.length} page{pages.length === 1 ? "" : "s"}. Email it to whoever asked for the form.
      </p>
      <div className="flex flex-wrap gap-3 justify-center">
        {method === "share" && (
          <button className="btn-primary text-lg px-6 py-3" onClick={() => void share()}>
            Send
          </button>
        )}
        <button
          className={method === "share" ? "btn-secondary" : "btn-primary text-lg px-6 py-3"}
          onClick={() => downloadBytes(done.bytes, done.file.name)}
        >
          Download PDF
        </button>
        <button className="btn-secondary" onClick={saveOriginals}>
          Save original photos
        </button>
      </div>
      {shareError && <div className="text-sm text-danger mt-4">{shareError}</div>}
      <p className="text-sm mt-8">
        Verify link:{" "}
        <a href={verifyUrl} className="text-accent break-all">
          {verifyUrl}
        </a>
      </p>
      <p className="text-xs text-text-muted mt-4 max-w-md mx-auto">
        Only a fingerprint of this PDF was recorded. The PDF and photos never left this device. Keep the original
        photos if you might ever need to show what you photographed.
      </p>
    </div>
  );
}

// Shared helpers for the route tests: a router at a given URL, and a stub
// PdfViewer that reports one Letter-size page and turns a click into a page click.
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { RenderedPage } from "../lib/pdf";

export function renderAt(url: string, routes: { path: string; element: ReactNode }[]) {
  window.history.replaceState(null, "", url); // crypto.ts reads the #key= fragment from window.location
  const Where = () => <div data-testid="location">{useLocation().pathname}</div>;
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        {routes.map((r) => (
          <Route key={r.path} path={r.path} element={r.element} />
        ))}
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );
}

export const letterPage = (): RenderedPage =>
  ({
    pageNumber: 1,
    widthPt: 612,
    heightPt: 792,
    widthPx: 612,
    heightPx: 792,
    canvas: document.createElement("canvas"),
  }) as unknown as RenderedPage;

export const pdfFile = (name = "contract.pdf", body = "%PDF-1.7 test") =>
  new File([body], name, { type: "application/pdf" });

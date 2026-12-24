import type { DrawingDocumentStore, DrawingsDocument } from "openalgo-charts/draw";
import { drawingsId } from "./documents";
import { SavedDocument } from "./savedDocument";

// Stands for "nothing stored". An object, so that "Replace it" on an unreadable document never sends null.
const NONE: DrawingsDocument = { version: 2, drawings: [] };

function parseDrawings(raw: unknown): DrawingsDocument | null {
  const doc = raw as Partial<DrawingsDocument> | null;
  return (doc?.version === 2 || doc?.version === 3) && Array.isArray(doc.drawings) ? (doc as DrawingsDocument) : null;
}

/** The chart's drawing store, one saved document for each stock. */
export class WorkspaceDrawings implements DrawingDocumentStore {
  private readonly documents = new Map<string, SavedDocument<DrawingsDocument | null>>();

  /** Call before the chart shows the stock: the chart reads drawings without waiting. */
  async prime(key: string): Promise<void> {
    await this.document(key).load();
  }

  document(key: string): SavedDocument<DrawingsDocument | null> {
    let saved = this.documents.get(key);
    if (!saved) {
      saved = new SavedDocument<DrawingsDocument | null>(drawingsId(key), parseDrawings, NONE);
      this.documents.set(key, saved);
    }
    return saved;
  }

  get(key: string): DrawingsDocument | null {
    const value = this.documents.get(key)?.snapshot.value;
    return value && value !== NONE ? value : null;
  }

  set(key: string, drawings: DrawingsDocument): boolean {
    this.document(key).set(drawings);
    return true;
  }

  /** The chart removes instead of saving an empty set. The server cannot delete, so save the empty document. */
  remove(key: string): void {
    if (this.get(key)) this.set(key, { version: 2, drawings: [] });
  }
}

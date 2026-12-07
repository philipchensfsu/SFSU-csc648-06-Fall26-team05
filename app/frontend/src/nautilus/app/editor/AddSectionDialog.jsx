import { useId, useState } from "react";
import { Modal } from "../ui";
import { MAX_CUSTOM_TITLE, cleanTitle } from "./addSection";

const CUSTOM = "custom";

// "Add a section": one of the missing standard sections, or a custom section
// the person names. onAdd(type) adds a standard one; onAddCustom(title) a
// custom one. canAddCustom is false once the PRD has 20 custom sections.
export function AddSectionDialog({ open, missing, canAddCustom = false, onAdd, onAddCustom, onClose }) {
  const ids = useId();
  const [picked, setPicked] = useState("");
  const [title, setTitle] = useState("");
  const [error, setError] = useState("");
  const choices = [...missing.map(([id]) => id), ...(canAddCustom ? [CUSTOM] : [])];
  const type = choices.includes(picked) ? picked : (choices[0] ?? "");
  const custom = type === CUSTOM;

  function close() {
    setPicked("");
    setTitle("");
    setError("");
    onClose();
  }

  return (
    <Modal open={open} title="Add a section" onClose={close}>
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (!type) return;
          if (!custom) {
            onAdd(type);
            close();
            return;
          }
          const name = cleanTitle(title);
          if (!name) {
            setError("Section name is required.");
            return;
          }
          onAddCustom(name);
          close();
        }}
      >
        <div className="nw-field">
          <label htmlFor={`${ids}-type`} className="nw-label">
            Section
          </label>
          <select
            id={`${ids}-type`}
            className="nw-select"
            value={type}
            onChange={(event) => {
              setPicked(event.target.value);
              setError("");
            }}
            data-autofocus
          >
            {missing.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
            {canAddCustom ? <option value={CUSTOM}>Custom section…</option> : null}
          </select>
        </div>
        {custom ? (
          <div className="nw-field">
            <label htmlFor={`${ids}-title`} className="nw-label">
              Section name
            </label>
            <input
              id={`${ids}-title`}
              className="nw-input"
              value={title}
              maxLength={MAX_CUSTOM_TITLE}
              autoComplete="off"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? `${ids}-error` : `${ids}-hint`}
              onChange={(event) => {
                setTitle(event.target.value);
                if (error) setError("");
              }}
            />
            {error ? (
              <p id={`${ids}-error`} className="nw-error">
                {error}
              </p>
            ) : (
              <p id={`${ids}-hint`} className="nw-hint">
                It goes at the end of the PRD. You can rename it later.
              </p>
            )}
          </div>
        ) : null}
        <div className="nw-modal-actions">
          <button type="button" className="nw-btn nw-btn-secondary" onClick={close}>
            Cancel
          </button>
          <button type="submit" className="nw-btn nw-btn-primary" disabled={!type}>
            Add section
          </button>
        </div>
      </form>
    </Modal>
  );
}

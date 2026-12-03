import { Modal } from "../ui";

// "Remove this section?": the section goes from the document now and from
// the PRD when it's saved. onRemove() removes it.
export function RemoveSectionDialog({ section, onRemove, onClose }) {
  return (
    <Modal open={Boolean(section)} title="Remove this section?" onClose={onClose}>
      <p className="nw-modal-text">
        <strong>{section?.title}</strong> and everything written in it leave the PRD when you save. Comments on it
        stay in the PRD&apos;s history.
      </p>
      <div className="nw-modal-actions">
        <button type="button" className="nw-btn nw-btn-secondary" onClick={onClose} data-autofocus>
          Cancel
        </button>
        <button type="button" className="nw-btn nw-btn-danger" onClick={onRemove}>
          Remove section
        </button>
      </div>
    </Modal>
  );
}

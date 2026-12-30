import { SendHorizontal, Square } from 'lucide-react';

interface Props {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
  running: boolean;
  disabled: boolean;
  placeholder?: string;
}

export function Composer({ value, onChange, onSubmit, onCancel, running, disabled, placeholder }: Props) {
  const canSend = !disabled && !running && value.trim().length > 0;
  return (
    <div className="composer">
      <textarea
        className="textarea"
        value={value}
        rows={2}
        spellCheck={false}
        placeholder={placeholder ?? 'Ask a question about the connected database…'}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            if (canSend) onSubmit();
          }
        }}
        aria-label="Your question"
      />
      {running ? (
        <button className="btn send" onClick={onCancel} title="Stop at the next step boundary">
          <Square size={13} /> Cancel
        </button>
      ) : (
        <button className="btn primary send" disabled={!canSend} onClick={onSubmit}>
          <SendHorizontal size={15} /> Ask
        </button>
      )}
    </div>
  );
}

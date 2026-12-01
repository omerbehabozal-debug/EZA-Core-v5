'use client';

import { useEffect, useId, useRef } from 'react';

export type ComposerPlusAction =
  | 'photo'
  | 'video'
  | 'file'
  | 'library'
  | 'knowledge';

type Props = {
  open: boolean;
  onClose: () => void;
  onAction: (action: ComposerPlusAction) => void;
  disabled?: boolean;
};

const ITEMS: Array<{ action: ComposerPlusAction; label: string; testId: string }> = [
  { action: 'photo', label: 'Fotoğraf yükle', testId: 'biz-composer-plus-photo' },
  { action: 'video', label: 'Video yükle', testId: 'biz-composer-plus-video' },
  { action: 'file', label: 'Dosya yükle', testId: 'biz-composer-plus-file' },
  { action: 'library', label: 'İçerik kütüphanesinden seç', testId: 'biz-composer-plus-library' },
  { action: 'knowledge', label: 'Bilgi havuzundan seç', testId: 'biz-composer-plus-knowledge' },
];

export default function ComposerPlusMenu({ open, onClose, onAction, disabled }: Props) {
  const menuId = useId();
  const firstRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!open) return;
    firstRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="biz-composer-plus-menu" role="menu" id={menuId} data-testid="biz-composer-plus-menu">
      {ITEMS.map((item, index) => (
        <button
          key={item.action}
          ref={index === 0 ? firstRef : undefined}
          type="button"
          role="menuitem"
          className="biz-composer-plus-item"
          data-testid={item.testId}
          disabled={disabled}
          onClick={() => {
            onAction(item.action);
            onClose();
          }}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}

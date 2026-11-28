import { useState } from 'react';

export type CompareSlot = { position?: number };

function listedPositions(offers: CompareSlot[], candidateCount: number, active: boolean): number[] | null {
  if (!active || offers.length < 3 || offers.length !== candidateCount) return null;
  const positions = offers.map(offer => offer.position);
  if (positions.some(position => !Number.isInteger(position) || position! < 1 || position! > offers.length)) return null;
  const unique = new Set(positions);
  if (unique.size !== positions.length) return null;
  for (let position = 1; position <= offers.length; position += 1) {
    if (!unique.has(position)) return null;
  }
  return positions as number[];
}

export function CompareOfferPair({ offers, candidateCount, active, disabled, onCompare }: {
  offers: CompareSlot[];
  candidateCount: number;
  active: boolean;
  disabled: boolean;
  onCompare: (message: string) => void;
}) {
  const positions = listedPositions(offers, candidateCount, active);
  const [picked, setPicked] = useState<number[]>([]);
  if (!positions) return null;
  const chosen = picked.filter((position, index) => positions.includes(position) && picked.indexOf(position) === index);
  const pair = chosen.length === 2 && chosen[0] !== chosen[1];
  return <div className="sl-chat-actions" role="group" aria-label="Сравнение двух позиций" data-compare-count={positions.length}>
    {positions.map(position => {
      const selected = chosen.includes(position);
      return <button type="button" className="secondary" key={position} aria-pressed={selected}
        data-compare-position={position}
        disabled={disabled || (!selected && chosen.length >= 2)}
        onClick={() => {
          if (disabled) return;
          setPicked(current => current.includes(position)
            ? current.filter(item => item !== position)
            : current.length >= 2 ? current : [...current, position]);
        }}>{selected ? `Позиция ${position} выбрана` : `Позиция ${position}`}</button>;
    })}
    <button type="button" disabled={disabled || !pair} onClick={() => {
      if (disabled || chosen[0] === chosen[1]) return;
      onCompare(`Сравните варианты ${chosen[0]} и ${chosen[1]}`);
    }}>Сравнить выбранные</button>
  </div>;
}

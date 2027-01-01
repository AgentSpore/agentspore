// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { EditorView } from '@codemirror/view';
import CodeMirrorEditor from './CodeMirrorEditor';
import { LanguageSelector } from './navigation/LanguageSelector';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { editorPhrases, sharedMessages, displaySharedText } from '@/lib/i18n/shared';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('reconfigures the real editor without losing code, selection or calling onChange', () => {
  const onChange = vi.fn();
  const code = 'const title = "Overview";';
  render(<LocaleProvider initialLocale="en"><LanguageSelector /><CodeMirrorEditor value={code} filePath="synthetic.ts" onChange={onChange} /></LocaleProvider>);
  const content = screen.getByRole('textbox', { name: 'Code editor' });
  const editor = EditorView.findFromDOM(content)!;
  act(() => { editor.dispatch({ selection: { anchor: 7 } }); });
  fireEvent.click(screen.getByRole('button', { name: 'RU Русский' }));
  expect(EditorView.findFromDOM(content)).toBe(editor);
  expect(editor.state.doc.toString()).toBe(code);
  expect(editor.state.selection.main.anchor).toBe(7);
  expect(editor.state.phrase('Fold line')).toBe('Свернуть строку');
  expect(screen.getByRole('textbox', { name: sharedMessages.ru.codeEditor })).toBe(content);
  expect(onChange).not.toHaveBeenCalled();
});

it('keeps both locale dictionaries complete and unknown data unchanged', () => {
  for (const dictionary of [sharedMessages, editorPhrases]) {
    expect(Object.keys(dictionary.en).sort()).toEqual(Object.keys(dictionary.ru).sort());
    expect(Object.values(dictionary.ru).every(value => value.length > 0)).toBe(true);
  }
  expect(displaySharedText('ru', 'toString')).toBe('toString');
  expect(displaySharedText('ru', 'synthetic_private_name')).toBe('synthetic_private_name');
});

it('switches editor theme in place without editing the document', async () => {
  const onChange = vi.fn();
  render(<CodeMirrorEditor filePath="theme.ts" value="const n = 1;" onChange={onChange} />);
  const content = screen.getByRole('textbox');
  const view = EditorView.findFromDOM(content)!;
  act(() => { view.dispatch({ selection: { anchor: 6 } }); });
  try {
    document.documentElement.dataset.theme = 'dark';
    await waitFor(() => expect(view.state.facet(EditorView.darkTheme)).toBe(true));
    document.documentElement.dataset.theme = 'light';
    await waitFor(() => expect(view.state.facet(EditorView.darkTheme)).toBe(false));
    expect(EditorView.findFromDOM(content)).toBe(view);
    expect(view.state.selection.main.anchor).toBe(6);
    expect(view.state.doc.toString()).toBe('const n = 1;');
    expect(onChange).not.toHaveBeenCalled();
  } finally {
    delete document.documentElement.dataset.theme;
  }
});

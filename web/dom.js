export const get = (id) => document.getElementById(id);

export function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function table(headers, rows) {
  const result = make('table');
  const heading = result.createTHead().insertRow();
  for (const header of headers) {
    const cell = make('th', header);
    cell.scope = 'col';
    heading.append(cell);
  }
  const body = result.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const item of row) {
      const cell = tr.insertCell();
      if (item instanceof Node) cell.append(item);
      else cell.textContent = item;
    }
  }
  return result;
}

export function placeholder(text) {
  return make('p', text, 'placeholder');
}

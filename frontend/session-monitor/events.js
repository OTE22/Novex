export function eventData(block) {
  const data = block.split("\n").find(line => line.startsWith("data: "));
  return data ? JSON.parse(data.slice(6)) : null;
}

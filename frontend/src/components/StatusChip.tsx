import { storeChip } from "../lib/format";
export default function StatusChip({ store }: { store: any }) {
  const c = storeChip(store);
  return <span className={"chip " + c.tone} role="status" title={c.detail}><i /> {c.text}{c.detail && <small>· {c.detail}</small>}</span>;
}

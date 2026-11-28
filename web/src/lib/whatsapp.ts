export function prettyPhone(phone: string) {
  if (phone.startsWith('91') && phone.length === 12) return `+91 ${phone.slice(2, 7)} ${phone.slice(7)}`;
  return phone ? `+${phone}` : '';
}

export function chatWhen(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' });
  }
  return date.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
}

export function rupees(value: number) {
  return `₹${value.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

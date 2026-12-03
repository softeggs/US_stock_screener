let context: AudioContext | undefined

export async function enableAudio() {
  if (!window.AudioContext) return
  context ??= new AudioContext()
  if (context.state === 'suspended') await context.resume()
}

export function chime(kind: 'alert' | 'timer') {
  if (!context || context.state !== 'running') return
  const audio = context
  const now = audio.currentTime
  const notes = kind === 'alert' ? [660, 880, 1046] : [523, 659]
  notes.forEach((frequency, index) => {
    const start = now + index * .16
    const wave = audio.createOscillator(), gain = audio.createGain()
    wave.frequency.value = frequency
    gain.gain.setValueAtTime(.001, start)
    gain.gain.exponentialRampToValueAtTime(kind === 'alert' ? .15 : .065, start + .025)
    gain.gain.exponentialRampToValueAtTime(.001, start + .22)
    wave.connect(gain).connect(audio.destination)
    wave.start(start)
    wave.stop(start + .23)
  })
}

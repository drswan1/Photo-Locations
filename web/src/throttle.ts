/** Runs fn right away; calls that follow within `ms` run it once more, at the end of that time. */
export const throttle = (fn: () => void, ms: number) => {
  let timer: ReturnType<typeof setTimeout> | undefined
  let last = -Infinity
  const run = () => {
    clearTimeout(timer)
    timer = undefined
    last = Date.now()
    fn()
  }
  const soon = () => {
    if (timer !== undefined) {
      return
    }
    const wait = last + ms - Date.now()
    if (wait <= 0) {
      run()
    } else {
      timer = setTimeout(run, wait)
    }
  }
  return Object.assign(soon, { now: run })
}

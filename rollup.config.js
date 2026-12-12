import deckyPlugin from '@decky/rollup'

const config = deckyPlugin({
  // Add your extra Rollup options here
})

if (!process.env.ROLLUP_WATCH) {
  if (Array.isArray(config.output)) {
    config.output.forEach((out) => {
      out.sourcemap = false
    })
  } else if (config.output) {
    config.output.sourcemap = false
  }
}

export default config

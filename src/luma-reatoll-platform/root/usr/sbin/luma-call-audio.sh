#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# M6 call audio routing: earpiece + main mic via the VoiceMMode1 FE (hw:0,2).
# Invoked by q6voiced on ModemManager call start/stop.
# Names, never numids: the voice DAI adds controls and shifts numid numbering.
set -eu
C() { amixer -c 0 cset name="$1" "$2" >/dev/null; }
case "$1" in
up)
    # Voice FE -> BE routing (q6voice-dai controls)
    C 'RX_CODEC_DMA_RX_0 Voice Mixer VoiceMMode1' 1
    C 'VoiceMMode1 Capture Mixer TX_CODEC_DMA_TX_3' 1
    # Earpiece BE chain (ert117 verified recipe, numid->name mapped)
    C 'RX_MACRO RX0 MUX' AIF1_PB
    C 'RX_MACRO RX1 MUX' ZERO
    C 'RX INT0_1 MIX1 INP0' RX0
    C 'RX INT0_2 MUX' ZERO
    C 'RX INT0 DEM MUX' CLSH_DSM_OUT
    C 'RX_RX0 Digital Volume' 96
    C 'RX_RX0 Mix Digital Volume' 96
    C 'RDAC3_MUX' RX1
    C 'EAR_RDAC Switch' on
    C 'RX_EAR Mode Switch' on
    C 'EAR_PA Volume' 0
    C 'HPHL Switch' 1
    C 'HPHR Switch' 0
    # Main mic BE chain (M1 verified recipe)
    C 'TX_AIF1_CAP Mixer DEC0' 1
    C 'TX DEC0 MUX' SWR_MIC
    C 'TX SMIC MUX0' ADC0
    C 'ADC1 Switch' 1
    C 'ADC1_MIXER Switch' 1
    C 'ADC1 Volume' 12
    ;;
down)
    C 'RX_CODEC_DMA_RX_0 Voice Mixer VoiceMMode1' 0
    C 'VoiceMMode1 Capture Mixer TX_CODEC_DMA_TX_3' 0
    C 'HPHL Switch' 0
    C 'ADC1 Switch' 0
    C 'ADC1_MIXER Switch' 0
    ;;
esac

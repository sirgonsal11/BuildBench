"""Step-by-step PC assembly guide, tailored to the parts a user picked.

A *build* is a small dict of choices that change how a PC goes together
(socket, board size, cooler type, ...) plus optional free-text part names.
`generate_steps(build)` turns it into an ordered list of steps; each step names
the 3D animation the guide page plays for it (see chat/static/chat/js/assembly.js).
"""

NAME_MAX_LENGTH = 80

# Each choice field: (key, label, [(value, label), ...]). The first option is the default.
CHOICE_FIELDS = [
    ('socket', 'CPU socket', [
        ('am5', 'AMD AM5'),
        ('am4', 'AMD AM4'),
        ('lga1700', 'Intel LGA1700'),
        ('lga1851', 'Intel LGA1851'),
    ]),
    ('board', 'Motherboard size', [
        ('atx', 'ATX'),
        ('matx', 'Micro-ATX'),
        ('itx', 'Mini-ITX'),
    ]),
    ('ram', 'RAM sticks', [
        ('2', '2 sticks'),
        ('1', '1 stick'),
        ('4', '4 sticks'),
    ]),
    ('storage', 'Storage', [
        ('m2', 'M.2 NVMe SSD'),
        ('sata', '2.5" SATA SSD'),
        ('both', 'Both'),
    ]),
    ('gpu', 'Graphics', [
        ('dedicated', 'Graphics card'),
        ('none', 'Integrated (no card)'),
    ]),
    ('cooler', 'CPU cooler', [
        ('air', 'Air tower'),
        ('aio', 'AIO liquid'),
        ('stock', 'Stock / box cooler'),
    ]),
    ('psu', 'Power supply', [
        ('modular', 'Modular cables'),
        ('fixed', 'Non-modular'),
    ]),
]

# Optional free-text names shown in the guide: (key, label, placeholder).
NAME_FIELDS = [
    ('cpu_name', 'CPU', 'e.g. Ryzen 7 7800X3D'),
    ('board_name', 'Motherboard', 'e.g. B650 Tomahawk'),
    ('ram_name', 'Memory', 'e.g. 32 GB DDR5-6000'),
    ('gpu_name', 'Graphics card', 'e.g. RTX 5070'),
    ('storage_name', 'Storage', 'e.g. 2 TB NVMe'),
    ('cooler_name', 'Cooler', 'e.g. Peerless Assassin 120'),
    ('psu_name', 'Power supply', 'e.g. 750 W Gold'),
    ('case_name', 'Case', 'e.g. Lancool 216'),
]

SOCKET_INFO = {
    'am5': {'brand': 'amd', 'memory': 'DDR5', 'load_plate': True, 'profile': 'EXPO'},
    'am4': {'brand': 'amd', 'memory': 'DDR4', 'load_plate': False, 'profile': 'DOCP/EXPO'},
    'lga1700': {'brand': 'intel', 'memory': 'DDR4 or DDR5 (whichever your board supports)', 'load_plate': True, 'profile': 'XMP'},
    'lga1851': {'brand': 'intel', 'memory': 'DDR5', 'load_plate': True, 'profile': 'XMP'},
}

BOARD_STANDOFFS = {'atx': 9, 'matx': 8, 'itx': 4}


def choice_values(key):
    for field_key, _, options in CHOICE_FIELDS:
        if field_key == key:
            return [value for value, _ in options]
    raise KeyError(key)


def normalize_build(params):
    """Return a clean build dict from untrusted params (e.g. request.GET).

    Unknown or missing choices fall back to the field's default; names are
    stripped and truncated. A Mini-ITX board has two RAM slots, so 4 sticks
    on ITX is reported in `issues` and treated as 2.
    """
    build = {}
    for key, _, options in CHOICE_FIELDS:
        value = str(params.get(key, '') or '').strip().lower()
        allowed = [v for v, _ in options]
        build[key] = value if value in allowed else allowed[0]
    for key, _, _ in NAME_FIELDS:
        build[key] = str(params.get(key, '') or '').strip()[:NAME_MAX_LENGTH]
    return build


def compatibility_issues(build):
    issues = []
    if build['board'] == 'itx' and build['ram'] == '4':
        issues.append(
            'Mini-ITX boards have only two RAM slots, so the guide installs two sticks. '
            'Check your RAM kit: a 4-stick kit will not fit.'
        )
    return issues


def ram_sticks(build):
    count = int(build['ram'])
    if build['board'] == 'itx':
        count = min(count, 2)
    return count


def _label(build, key, fallback):
    name = build.get(key)
    return f'{fallback} ({name})' if name else fallback


def _step(step_id, title, part, anim, stage, summary, instructions, warnings=(), tip=''):
    return {
        'id': step_id,
        'title': title,
        'part': part,
        'anim': anim,
        'stage': stage,
        'summary': summary,
        'instructions': list(instructions),
        'warnings': list(warnings),
        'tip': tip,
    }


def _cpu_step(build):
    cpu = _label(build, 'cpu_name', 'the CPU')
    if build['socket'] == 'am4':
        instructions = [
            'Lift the socket lever straight up to 90°.',
            f'Hold {cpu} by its edges. Line up the small gold triangle on the CPU with the triangle on the corner of the socket.',
            'Lower it straight down. It should drop in under its own weight — never push.',
            'Lower the lever back down until it clicks under its tab.',
        ]
        warnings = [
            'AM4 CPUs have pins on the bottom. If the CPU does not drop in freely, stop and re-check the triangle; forcing it bends pins.',
        ]
    else:
        instructions = [
            'Push the socket lever down and out to release it, then lift it.',
            'Swing the metal load plate open. Leave the plastic socket cover on for now.',
            f'Hold {cpu} by its edges. Line up the gold triangle (and the notches on the sides) with the socket, then lower it straight in.',
            'Close the load plate and push the lever back under its hook. The plastic cover pops off on its own — keep it in case you return the board.',
        ]
        warnings = [
            'The pins are in the socket. Never touch them or drop anything on them: a bent socket pin can ruin the board.',
            'Closing the lever takes real force. That is normal once the CPU is seated correctly.',
        ]
    return _step(
        'cpu', 'Seat the CPU', 'cpu', 'cpu', 'bench',
        f'Install {cpu} in the {dict(CHOICE_FIELDS[0][2])[build["socket"]]} socket while the board lies flat on its box.',
        instructions, warnings,
        tip='Keep the CPU\'s clamshell box — it is the safest place for the CPU if you ever take it out again.',
    )


def _cooler_step(build, stage):
    cooler = _label(build, 'cooler_name', 'the cooler')
    intel = SOCKET_INFO[build['socket']]['brand'] == 'intel'
    paste = [
        'Peel the plastic film off the bottom of the cooler.',
        'If the cooler has no pre-applied paste, put a pea-sized dot of thermal paste in the middle of the CPU. Mounting pressure spreads it.',
    ]
    if build['cooler'] == 'stock':
        if intel:
            mount = [
                'Line up the four push pins with the holes around the socket, fan cable towards the CPU_FAN header.',
                'Push down two diagonally opposite pins until they click, then the other two.',
            ]
        else:
            mount = [
                'Hook the cooler\'s clips over the plastic brackets on both sides of the socket (or line up its screws with the backplate).',
                'Close the cam lever or tighten the screws a few turns at a time, in a cross pattern.',
            ]
    else:
        bracket = (
            'Fit the cooler\'s backplate behind the socket from the back of the board, then its mounting bars on the front.'
            if intel else
            'Remove the plastic brackets on either side of the socket (keep the stock backplate behind the board), then fit the cooler\'s mounting bars.'
        )
        mount = [
            bracket,
            'Lower the heatsink straight onto the CPU and tighten its two screws a few turns at a time, alternating sides.',
            'Clip the fan on so it blows towards the back of the case (towards the rear I/O).',
        ]
    warnings = ['Forgetting the plastic film on the cooler base is the most common mistake here — the CPU will overheat within minutes.']
    if build['board'] == 'itx':
        warnings.append('On Mini-ITX there is little room once the board is in the case, so the cooler goes on now.')
    return _step(
        'cooler', 'Apply paste and mount the cooler', 'cooler', 'cooler', stage,
        f'Spread thermal paste and mount {cooler} on the CPU.',
        paste + mount + ['Plug the fan cable into the CPU_FAN header.'],
        warnings,
        tip='Check that the heatsink does not hang over the first RAM slot. If it does, raise the fan slightly on its clips.',
    )



def _pump_step(build):
    intel = SOCKET_INFO[build['socket']]['brand'] == 'intel'
    bracket = (
        'Fit the AIO\'s backplate behind the socket from the back of the board, then screw the standoffs in from the front.'
        if intel else
        'Remove the plastic brackets on either side of the socket (keep the stock backplate behind the board), then screw in the AIO\'s AMD standoffs.'
    )
    return _step(
        'pump', 'Mount the AIO pump block', 'pump', 'pump', 'case',
        'Spread thermal paste and mount the pump block on the CPU.',
        [
            'Peel the plastic film off the cold plate on the bottom of the pump block.',
            'If the cold plate has no pre-applied paste, put a pea-sized dot of thermal paste in the middle of the CPU. Mounting pressure spreads it.',
            bracket,
            'Turn the pump so the tubes have slack and do not press against the RAM or the radiator fans, then lower it straight onto the CPU.',
            'Tighten the thumbscrews a few turns at a time in a cross pattern until they stop.',
            'Plug the pump cable into AIO_PUMP (or CPU_FAN) and the radiator fans into CPU_OPT / SYS_FAN.',
        ],
        ['Forgetting the plastic film on the cold plate is the most common mistake here — the CPU will overheat within minutes.'],
        tip='Before tightening, turn the pump so its logo reads upright and the tubes run to the radiator without kinking.',
    )

def generate_steps(build):
    """Return the ordered list of assembly steps for a normalized build."""
    info = SOCKET_INFO[build['socket']]
    sticks = ram_sticks(build)
    has_m2 = build['storage'] in ('m2', 'both')
    has_sata = build['storage'] in ('sata', 'both')
    has_gpu = build['gpu'] == 'dedicated'
    aio = build['cooler'] == 'aio'
    board_label = dict(CHOICE_FIELDS[1][2])[build['board']]

    steps = [
        _step(
            'prep', 'Prepare your workspace', 'board', 'prep', 'bench',
            'Clear a table, unbox the motherboard and lay it flat on top of its box.',
            [
                'Work on a hard table with good light. Avoid carpet.',
                'Touch a metal part of the case (or wear an anti-static strap) before handling parts.',
                f'Lay {_label(build, "board_name", "the motherboard")} on its box (not on the anti-static bag — its outside can conduct).',
                'Keep the motherboard manual open. It shows exactly which slots and headers to use.',
            ],
            ['Handle boards and cards by their edges. Do not touch gold contacts or pins.'],
            tip='A magnetic screwdriver (Phillips #2) and a small bowl for screws save a lot of time.',
        ),
        _cpu_step(build),
    ]

    if has_m2:
        steps.append(_step(
            'm2', 'Install the M.2 SSD', 'm2', 'm2', 'bench',
            f'Fit {_label(build, "storage_name", "the NVMe drive")} into the main M.2 slot under the CPU.',
            [
                'Remove the M.2 heatsink cover (if your board has one) and the small screw or latch at the end of the slot.',
                'Slide the drive into the slot at a ~30° angle, label facing up.',
                'Press the far end down flat and secure it with the screw or the tool-free latch.',
                'Put the heatsink back on.',
            ],
            ['Peel the plastic film off the heatsink\'s thermal pad before you put it back. It is easy to miss.'],
            tip='Use the slot nearest the CPU — it is usually the fastest one, wired straight to the processor.',
        ))

    slots = 'A2 and B2 (the second and fourth slots from the CPU)' if sticks == 2 else (
        'A2 (the second slot from the CPU)' if sticks == 1 else 'all four slots')
    if build['board'] == 'itx':
        slots = 'both slots' if sticks == 2 else 'the slot your manual lists first'
    steps.append(_step(
        'ram', f'Install {sticks} RAM stick{"s" if sticks > 1 else ""}', 'ram', 'ram', 'bench',
        f'Press {_label(build, "ram_name", "the memory")} into {slots}.',
        [
            f'Your socket uses {info["memory"]} memory.',
            'Open the clips at the end of each slot you will use (some boards have clips on one end only).',
            'Line up the notch on the stick with the key in the slot — it only fits one way.',
            'Push down firmly with both thumbs until the clips snap shut on their own.',
        ],
        [
            f'Use {slots}. Putting two sticks side by side in A1/A2 runs them in single-channel mode and costs performance.',
            'A stick that is not fully seated is the top reason a new PC will not turn on. Both ends should be level.',
        ],
        tip=f'After the first boot, turn on {info["profile"]} in the BIOS or the RAM runs below its rated speed.',
    ))

    if not aio:
        steps.append(_cooler_step(build, 'bench'))

    steps.append(_step(
        'standoffs', 'Prepare the case', 'case', 'standoffs', 'case',
        f'Check the standoffs match a {board_label} board and fit the I/O shield.',
        [
            'Lay the case on its side, side panel removed.',
            f'Make sure there is a standoff behind every mounting hole on the board — a {board_label} board uses up to {BOARD_STANDOFFS[build["board"]]}. Most cases ship with ATX standoffs pre-installed.',
            'If your board did not come with the I/O shield already attached, press the shield into the rear opening from inside the case until all four corners click.',
        ],
        [
            'Remove any standoff that does not line up with a hole in the board. An extra standoff can short the board.',
            'Check the I/O shield is the right way up (match it to the ports on the board) before the board goes in.',
        ],
    ))

    psu_steps = [
        'Slide the power supply into the bottom rear of the case.',
        'If the case has a vent and dust filter underneath, point the PSU fan down; otherwise point it up.',
        'Secure it with four screws from the back of the case.',
    ]
    if build['psu'] == 'modular':
        psu_steps.insert(0, 'Plug in only the cables you need: 24-pin motherboard, 8-pin CPU (EPS)'
                         + (', PCIe for the graphics card' if has_gpu else '')
                         + (', SATA power' if has_sata else '') + '.')
    else:
        psu_steps.append('Tuck unused cables out of the way (a PSU shroud or the space behind the motherboard tray works).')
    steps.append(_step(
        'psu', 'Install the power supply', 'psu', 'psu', 'case',
        f'Mount {_label(build, "psu_name", "the PSU")} in the case.',
        psu_steps,
        ['Keep the switch on the back of the PSU off (O) until you are ready for the first boot.'],
    ))

    if aio:
        steps.append(_step(
            'radiator', 'Mount the AIO radiator', 'radiator', 'radiator', 'case',
            f'Screw the radiator of {_label(build, "cooler_name", "the AIO")} to the top of the case.',
            [
                'Attach the fans to the radiator first if they are not pre-mounted.',
                'Hold the radiator against the top of the case with the tubes towards the front, and screw it in.',
                'Plan where the tubes will reach the CPU before tightening every screw.',
            ],
            ['The pump must not be the highest point of the loop — air collects there and makes noise. A top-mounted radiator avoids this.'],
            tip='Fans on a top radiator should exhaust (blow out of the case).',
        ))

    steps.append(_step(
        'board', 'Install the motherboard', 'board', 'board', 'case',
        'Lower the board into the case and screw it to the standoffs.',
        [
            'Hold the board by the CPU cooler (if fitted) or its edges and lower it in at an angle, rear ports first.',
            'Slide the ports into the I/O shield, then lay the board flat on the standoffs.',
            'Line up the holes and drive in the screws until snug — start with the centre one.',
        ],
        [
            'Look through the I/O shield from outside: its metal tabs must sit around the ports, not inside them.',
            'Do not overtighten the screws. Snug is enough.',
        ],
    ))

    if aio:
        steps.append(_pump_step(build))

    if has_sata:
        steps.append(_step(
            'sata', 'Install the SATA SSD', 'sata', 'sata', 'case',
            f'Mount {_label(build, "storage_name", "the 2.5-inch SSD")} and connect it.',
            [
                'Screw the SSD to a 2.5" mount (often behind the motherboard tray or on the PSU shroud).',
                'Connect a SATA data cable from the drive to a SATA port on the board.',
                'Connect a SATA power cable from the PSU to the drive.',
            ],
            ['SATA needs two cables — data to the board, power to the PSU. A drive with only one connected will not show up.'],
        ))

    if has_gpu:
        steps.append(_step(
            'gpu', 'Install the graphics card', 'gpu', 'gpu', 'case',
            f'Seat {_label(build, "gpu_name", "the graphics card")} in the top PCIe x16 slot.',
            [
                'Remove the slot covers on the back of the case next to the top long PCIe slot (usually two or three).',
                'Open the latch at the end of the PCIe slot.',
                'Line up the card with the slot and push down evenly until the latch clicks.',
                'Screw the card\'s bracket to the case where the slot covers were.',
            ],
            ['Use the top x16 slot (closest to the CPU). Lower long slots are often wired with fewer lanes.'],
            tip='Heavy cards can sag. Use the support bracket that came with the card or case if there is one.',
        ))

    cables = [
        'Connect the 24-pin cable to the long connector on the right edge of the board.',
        'Connect the 8-pin CPU (EPS) cable to the connector at the top-left corner, near the rear ports.',
    ]
    if has_gpu:
        cables.append('Connect the PCIe power cable(s) to the graphics card, one separate cable per socket if the card needs more than one.')
    cables += [
        'Connect the case front-panel wires (power switch, reset, LEDs) to the F_PANEL header — your manual shows the pin layout.',
        'Connect front USB, front audio (HD_AUDIO) and case fans to their headers.',
    ]
    warnings = [
        'The CPU 8-pin (EPS) and graphics card 8-pin (PCIe) plugs look alike but are keyed differently. Never force one into the other socket.',
        'Push the 24-pin and 8-pin until their clips latch. A half-seated power cable stops the PC from starting.',
    ]
    if has_gpu:
        warnings.append('For a 12V-2x6 (12VHPWR) connector, push it in all the way with no gap — a loose fit can overheat.')
    steps.append(_step(
        'cables', 'Connect the cables', 'cables', 'cables', 'case',
        'Run power and front-panel cables, routing them behind the motherboard tray where you can.',
        cables, warnings,
    ))

    boot = [
        'Leave the side panel off for now.',
        'Plug your monitor into the ' + ('graphics card, not the motherboard\'s video port.' if has_gpu
                                        else 'motherboard\'s video port (HDMI / DisplayPort).'),
        'Plug in power, turn the PSU switch on (I) and press the case power button.',
        'Enter the BIOS (usually Del or F2). Check that the CPU, all RAM and your drive(s) are detected.',
        f'Turn on {info["profile"]} for full memory speed, then save and install your operating system.',
        'If everything works, put the side panel on.',
    ]
    boot_warnings = []
    if build['socket'] in ('am5', 'lga1851') or 'DDR5' in info['memory']:
        boot_warnings.append('With new DDR5 memory the first start can show a black screen for a few minutes while the board trains the memory. Wait before assuming something is wrong.')
    if not has_gpu:
        boot_warnings.append('Without a graphics card your CPU needs integrated graphics. Intel "F" models and most AM4 Ryzen (without a "G") have none.')
    boot_warnings.append('No picture? Check the debug LEDs on the board: CPU, DRAM, VGA or BOOT tells you where to look.')
    steps.append(_step(
        'boot', 'First boot', 'case', 'boot', 'case',
        'Power on with the side panel off and check everything is detected.',
        boot, boot_warnings,
    ))
    return steps


def build_summary(build):
    """Human-readable (label, value) rows for the build, for the guide sidebar."""
    rows = []
    for key, label, options in CHOICE_FIELDS:
        rows.append((label, dict(options)[build[key]]))
    return rows

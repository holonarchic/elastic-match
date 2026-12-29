# Control room design principles

Approved by the owner on 2026-12-29 (decision 39), after four moving sketches. Every change to `elastic_match/ui` follows these. The approved sketch is [ui-sketch.html](ui-sketch.html): open it in a browser. It runs on made-up jobs and calls nothing.

## 1. One state machine is the whole dashboard

- There are no other pages, tabs or side panels. Whatever the person needs is a unit of the machine, or opens inside one.
- Processes and buckets alternate around one loop. A process takes jobs from the bucket before it and puts them in the bucket after it: Find jobs, *Found*, Sort, *Sorted*, Score fit, *Scored*, Pick the best, *Picked*, Read forms, *Form read*, Write resumes, *Ready*, Submit, *Sent*, Check replies, *Replied*, then Watching.
- Side branches hold what leaves the loop: *Set aside* and *Needs you*. History sits on the canvas too.

## 2. Motion means something is happening

- It runs by itself once started, and the screen moves itself.
- Only what is really running moves. Nothing is animated for decoration, and nothing is shown moving that the program didn't do.
- A job is a card. When its stage changes, the card travels along the loop to its new bucket.
- The screen always says what is running, on what, for how long and why.
- With "reduce motion" set on the computer, things change place without travelling.

## 3. Every process has a valve

- Each process has its own stop/resume switch. A stopped one closes a red gate, and jobs collect in the bucket before it while the others carry on.
- The whole machine can be paused, and can pause after every process so the person can check it.

## 4. Units are holons

- A unit is a whole of its own and a part of the machine. It expands in place into its details and collapses back; it never calls up a panel somewhere else.
- An opened process is a smaller machine of its own steps. Opened buckets and cards show their own details in the same way.
- A growing unit pushes its neighbours aside. It never covers them.
- A limit or setting lives inside the process it limits.

## 5. An infinite canvas

- Pan and zoom freely. The page's size never decides the layout.
- Zoomed out, a unit shows only what can still be read: its name, its count and whether it is running. Zoomed in, it shows cards, controls and steps.
- The camera follows the running process. Touching the canvas hands it to the person; one key gives it back. Another key shows everything, and a small map shows where you are.

## 6. Neumorphic, in a LinkedIn-style palette

- One soft material. Raised things can be pressed or opened; sunken things hold something.
- Controls are icon keys and switches, not buttons with words. Each has a name on hover and for screen readers. Words are for names, states and content, and for confirming a step that can't be undone.
- A colour has one meaning everywhere:

| Colour | Hex | Meaning |
|---|---|---|
| Cool grey | `#e9edf2` | the material; shadows `#ffffff` and `#c0cad6` |
| White | `#ffffff` | a job card |
| Blue | `#0a66c2` | running, or selected |
| Green | `#057642` | switched on, or a good result |
| Gold | `#f5c04e` | needs you |
| Red | `#c4161c` | stopped, or failed |
| Ink, slate | `#1d2226`, `#50606f` | text |

- Type is Source Sans 3, shipped with the page: the page loads nothing from the internet.

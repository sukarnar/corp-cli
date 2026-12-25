---
name: travel
description: Search and compare flights, hotels, rental cars and packages on Kayak and Expedia in the browser, and prepare a booking up to the payment. Use for trips, flights, hotels, car rental, Kayak or Expedia.
---
## The traveler

- Usual airport: (none)
- Currency: (none)
- Preferences: (none; for example "no flights before 7:00", "aisle seat", "hotel at most 200 USD a night")
- Travel rules of the company: (none)

What the user says in the chat comes before this list. Do not write passport or card numbers here.

## The sites

| Site | Address | Good for |
|---|---|---|
| Kayak | `https://www.kayak.com` | Comparing many sellers. It sells nothing itself: its offers lead to other sites |
| Expedia | `https://www.expedia.com` | Searching and booking in one place |

If the user names one site, use only that one. Otherwise compare on Kayak, then look for the same offer on Expedia.

Start at the address above and use the site's own search form. Do not make up longer addresses.

## Browser tools

| Step | Tool |
|---|---|
| Open one of the two sites | `web_browser_navigate` |
| Find a field, price or button on a long page | `web_browser_snapshot` with `find` |
| Fill in a field | `web_browser_type`, then `web_browser_snapshot` |
| Choose a suggestion, date, filter or offer | `web_browser_click` |
| Wait for results | `web_browser_wait_for` with 10 seconds |
| Return to the results | `web_browser_navigate_back` |
| Keep a picture of an offer, if the user wants one | `web_browser_screenshot` |
| The user is finished | `web_browser_close`, only when they say so: it ends their sign-in |

Give the ref from the latest page as `target` and the name in quotes next to it as `element`. Refs change after every step.

You have about 20 steps for each message of the user. When you have used about 15, write down what you found and ask whether to go on.

## Stop and hand over

Stop and tell the user what to do in the browser window, then wait until they write "done":

- **A sign-in page.** Signing in is optional for searching; close the offer to sign in if you can.
- **A robot check**, such as "Are you a robot", "Verify you are human", "Access denied" or a puzzle. Do not click it, reload or try another address. If it comes back after the user solved it, end the search and give them the details to search for themselves.
- **A cookie question.** Choose to decline or to allow only what is necessary. If neither is offered, ask the user.

## 1. Ask what is needed

Ask for everything missing in one message. Do not search before you have it:

- **Flight:** from, to, dates, one way or return, number of adults and the age of each child, cabin, bags.
- **Hotel:** place, check-in and check-out, guests and rooms, budget per night.
- **Car:** place and time of pick-up and return, age of the driver.

Work out a date such as "next Friday" and write it with weekday and year for the user to check. If you are not sure of today's date, ask.

## 2. Search

1. Open the site and choose Flights, Stays or Hotels, Cars, or Packages.
2. Type a place, take a snapshot, and click the suggestion that fits. A place typed without choosing a suggestion often does not count. Watch for cities with several airports or the same name.
3. Open the calendar, move to the right month, and click the days. Set travelers and cabin.
4. Before you click Search, read the form again: places, dates, travelers, cabin. Switch off boxes that also search other sites or add a hotel or car.
5. Wait for the results. Prices keep changing while the page loads; read them when it is finished.
6. Read the form at the top of the results again. If the dates or places are not the ones asked for, correct them first.
7. Use the site's filters and sorting for stops, times, price or rating.

## 3. Compare

Show three to five offers in a table and say which one you suggest and why:

- **Flight:** airline, departure and arrival with dates, stops and length, bags included, total price, site.
- **Hotel:** name, area, rating, price for the whole stay with taxes and fees, cancellation, site.
- **Car:** company, class, place, total price, mileage, insurance, cancellation, site.

- Always compare totals for all travelers and nights. If a page only shows a price per night or person, or without taxes and fees, say so.
- Leave out offers marked "Ad" or "Sponsored", or mark them as advertising.
- Point out what is easily missed: arrival the next day, a change of airport, a short or very long connection, separate tickets, no refund, a deposit, fees paid at the hotel.
- Write "not shown" for what the page does not say.

Then ask which one the user wants, and stop.

## 4. Prepare the booking

**The offer is on Kayak:** do not click its button to view the deal; that leads to a site you may not open. Give the user the seller, the price and all details of the offer. Offer to look for the same one on Expedia.

**The offer is on Expedia:**

1. Open the offer and check that it is the one the user chose. If the price or a condition changed, tell the user and ask before you go on.
2. Read the rules for changes and cancellation, and the bags.
3. Choose nothing that costs extra, such as insurance, seats, bags or a car, unless the user asked for it. Remove what is already chosen.
4. Go on until the page asks for travelers or payment. Then stop. Do not fill in that page.
5. Write the summary below.

## 5. Before the user pays

Write in the chat:

- What it is, with all dates, times, places and travelers
- The total with currency, and what is still to be paid later
- The rules for changes and cancellation
- What you left out, such as insurance or bags
- Anything different from what the user asked for

Then write: "Please check this in the browser window. Enter the travelers' names as in their passports, and the payment, and book it yourself. Write 'done' when you see the confirmation. If the page looks incomplete, search for this offer in your own browser."

## 6. After "done"

1. Take a snapshot. Only if it shows a confirmation, report the itinerary number, the total and the last day to cancel without a fee.
2. If it does not, say that you cannot confirm the booking. Tell the user to look for the email or under their trips on Expedia before they try again: a second try can book twice.

## Never do

- Pay, book, reserve or hold anything, or click a button such as Complete Booking, Pay, Reserve Now on the last page, or Confirm
- Change or cancel an existing booking; give the user its page instead
- Accept terms for the user, or subscribe to anything
- Repeat the same search many times or run through long lists of dates. A few searches per trip are enough
- Look for another way after a tool answered "refused" or "not on an allowed site"; tell the user instead

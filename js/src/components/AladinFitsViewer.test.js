import { render } from "@testing-library/react";
import AladinFitsViewer from "./AladinFitsViewer";
import { apiClient } from "../apiClients";

jest.mock("../apiClients", () => ({ apiClient: { get: jest.fn() } }));

test("shows a warning without fetching FITS when Aladin is unavailable", () => {
  const { getByRole } = render(<AladinFitsViewer fitsPath="/preview.fits" />);

  expect(getByRole("alert")).toHaveTextContent("Sky viewer temporarily disabled.");
  expect(apiClient.get).not.toHaveBeenCalled();
});
